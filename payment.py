"""BSC USDT-BEP20 payment verification via BSCScan API."""
import requests
import config

USDT_BEP20     = "0x55d398326f99059fF775485246999027B3197955"
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
USDT_DECIMALS  = 18
MIN_AMOUNT     = 10.0
CONFIRMATIONS  = 3
BSCSCAN_API    = "https://api.bscscan.com/api"


def verify_bsc_payment(tx_hash: str) -> tuple[bool, str]:
    """
    Verify a BSC USDT-BEP20 payment of ≥$10 to config.PAYMENT_WALLET.
    Returns (success, human-readable message).
    """
    if not config.PAYMENT_WALLET:
        return False, "❌ Payment wallet not configured — contact the admin."

    key = config.BSCSCAN_API_KEY or "YourApiKeyToken"

    try:
        r = requests.get(BSCSCAN_API, params={
            "module":  "proxy",
            "action":  "eth_getTransactionReceipt",
            "txhash":  tx_hash,
            "apikey":  key,
        }, timeout=(5, 15))
        receipt = r.json().get("result")

        if not receipt:
            return False, "❌ Transaction not found. Check the hash and try again."

        if receipt.get("status") == "0x0":
            return False, "❌ Transaction failed on-chain."

        # Confirmations
        tx_block  = int(receipt.get("blockNumber", "0x0"), 16)
        r2        = requests.get(BSCSCAN_API, params={
            "module": "proxy", "action": "eth_blockNumber", "apikey": key,
        }, timeout=(5, 10))
        cur_block = int(r2.json().get("result", "0x0"), 16)
        confs     = cur_block - tx_block
        if confs < CONFIRMATIONS:
            return False, (f"⏳ Only {confs}/{CONFIRMATIONS} confirmation(s). "
                           "Wait ~30 s and try again.")

        # Parse Transfer event logs
        wallet_lower = config.PAYMENT_WALLET.lower()
        for log in receipt.get("logs", []):
            if log.get("address", "").lower() != USDT_BEP20.lower():
                continue
            topics = log.get("topics", [])
            if len(topics) < 3 or topics[0].lower() != TRANSFER_TOPIC:
                continue
            to_addr = "0x" + topics[2][-40:]
            if to_addr.lower() != wallet_lower:
                continue
            amount = int(log.get("data", "0x0"), 16) / 10 ** USDT_DECIMALS
            if amount >= MIN_AMOUNT:
                return True, f"✅ Payment verified — {amount:.2f} USDT received."
            return False, (f"❌ Only {amount:.2f} USDT found "
                           f"(minimum is {MIN_AMOUNT:.0f} USDT).")

        return False, "❌ No USDT transfer to the payment wallet found in this transaction."

    except Exception as e:
        return False, f"❌ Verification error: {e}"

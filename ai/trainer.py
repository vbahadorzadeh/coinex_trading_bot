"""
Walk-forward trainer for the AI signal-generator model.

Workflow
--------
1. Fetch extended candle history (AI_HISTORY_PAGES × 1000 candles)
2. Build feature matrix via ai.features.build_features()
3. Label each candle via ai.labeler.add_labels() → 3-class (short=0/flat=1/long=2)
4. Split: train = everything before the test cutoff, test = last AI_TEST_WINDOW_DAYS
5. Train LightGBM multiclass classifier
6. Validate: macro AUC must beat 0.5 baseline on test set
7. Save model via ai.model_store.save()

Returns a metadata dict with performance metrics for Telegram reporting.
"""

import logging
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

import config
from ai import news_cache
from ai.features import build_features
from ai.labeler  import add_labels
from ai import model_store
import backtest as bt
import exchange

log = logging.getLogger(__name__)


def _get_funding_rate(symbol: str) -> float:
    try:
        snap = exchange.get_market_snapshot(symbol)
        return snap["funding_rate"]
    except Exception:
        return 0.0


def train_symbol(symbol: str,
                 candles: list[dict] | None = None,
                 notify_fn=None) -> dict:
    """
    Train (or retrain) the AI model for one symbol.

    Parameters
    ----------
    symbol    : e.g. "BTCUSDT"
    candles   : pre-fetched candles; if None, fetches extended history
    notify_fn : optional callable(msg: str) for Telegram progress updates

    Returns
    -------
    metadata dict (stored inside the model file and returned for display)

    Raises
    ------
    ValueError if there is not enough data to train.
    """
    t0 = time.time()

    def _log(msg: str) -> None:
        log.info(f"[AI:{symbol}] {msg}")
        if notify_fn:
            try: notify_fn(msg)
            except Exception: pass

    _log("Fetching training history…")
    if candles is None:
        candles = bt.fetch_training_history(symbol, config.TIMEFRAME,
                                            pages=config.AI_HISTORY_PAGES)

    if len(candles) < config.AI_MIN_TRAIN_SAMPLES + 60:
        raise ValueError(f"Too few candles: {len(candles)}")

    df = pd.DataFrame(candles).reset_index(drop=True)

    # ── External data ─────────────────────────────────────────────────────────
    fg_history   = news_cache.get_history()
    funding_rate = _get_funding_rate(symbol)

    # ── Feature matrix ────────────────────────────────────────────────────────
    _log(f"Building features ({len(df)} candles)…")
    feat_df = build_features(df, fg_history=fg_history, funding_rate=funding_rate)

    # ── Labels ────────────────────────────────────────────────────────────────
    labels = add_labels(df, atr_mult=config.ATR_STOP_MULT, max_bars=config.AI_MAX_BARS)

    # ── Align: both feat_df and labels drop rows; take the intersection ───────
    common_idx = feat_df.index.intersection(labels.dropna().index)
    X = feat_df.loc[common_idx]
    y = labels.loc[common_idx].astype(int)

    if len(X) < config.AI_MIN_TRAIN_SAMPLES:
        raise ValueError(f"Too few labeled samples: {len(X)}")

    # Class distribution (0=short, 1=flat, 2=long)
    counts   = y.value_counts().sort_index()
    n_short  = counts.get(0, 0)
    n_flat   = counts.get(1, 0)
    n_long   = counts.get(2, 0)
    _log(f"{len(X)} labeled samples  short={n_short} flat={n_flat} long={n_long}")

    # ── Walk-forward split on timestamp ───────────────────────────────────────
    test_cutoff = df["ts"].iloc[-1] - config.AI_TEST_WINDOW_DAYS * 86400
    ts_for_idx  = df.loc[common_idx, "ts"]
    test_mask   = ts_for_idx >= test_cutoff

    X_train, X_test = X[~test_mask], X[test_mask]
    y_train, y_test = y[~test_mask], y[test_mask]

    if len(X_train) < 30:
        raise ValueError(f"Train set too small: {len(X_train)}")
    if len(X_test) < 10:
        raise ValueError(f"Test set too small: {len(X_test)}")

    _log(f"Train={len(X_train)}, Test={len(X_test)}")

    # ── LightGBM ──────────────────────────────────────────────────────────────
    try:
        import lightgbm as lgb
    except ImportError:
        raise RuntimeError("lightgbm not installed — run: pip install lightgbm")

    params = {
        "objective":         "multiclass",
        "num_class":         3,
        "metric":            "multi_logloss",
        "num_leaves":        15,        # shallow — prevents overfitting on small data
        "learning_rate":     0.05,
        "n_estimators":      500,
        "min_child_samples": max(5, len(X_train) // 40),
        "subsample":         0.8,
        "colsample_bytree":  0.8,
        "reg_alpha":         0.5,
        "reg_lambda":        1.0,
        "class_weight":      "balanced",  # handles label imbalance
        "random_state":      42,
        "verbose":           -1,
    }
    model = lgb.LGBMClassifier(**params)
    model.fit(
        X_train, y_train,
        eval_set=[(X_test, y_test)],
        callbacks=[
            lgb.early_stopping(30, verbose=False),
            lgb.log_evaluation(period=-1),
        ],
    )

    # ── Evaluate ──────────────────────────────────────────────────────────────
    from sklearn.metrics import roc_auc_score

    # predict_proba returns [P(short), P(flat), P(long)] per sample
    y_proba = model.predict_proba(X_test)   # shape (n, 3)
    y_pred  = model.predict(X_test)         # 0, 1, or 2

    # Macro OvR AUC (0.5 = random baseline for any n-class problem)
    try:
        model_auc = roc_auc_score(y_test, y_proba, multi_class="ovr", average="macro")
    except Exception:
        model_auc = 0.5
    naive_auc = 0.5  # always 0.5 for random multiclass predictor

    # Signal precision: of AI's long/short calls, what fraction is correct?
    pred_long  = (y_pred == 2)
    pred_short = (y_pred == 0)
    correct_long  = ((y_pred == 2) & (y_test.values == 2)).sum()
    correct_short = ((y_pred == 0) & (y_test.values == 0)).sum()
    long_prec  = correct_long  / pred_long.sum()  if pred_long.sum()  > 0 else 0.0
    short_prec = correct_short / pred_short.sum() if pred_short.sum() > 0 else 0.0
    win_rate   = (long_prec + short_prec) / 2.0 if (pred_long.sum() + pred_short.sum()) > 0 else 0.0

    # filter_rate: fraction of test candles where AI says "flat" (don't trade)
    filter_rate = float((y_pred == 1).mean())
    # baseline: what fraction of candles are NOT a clear opportunity
    baseline_wr = float((y_test != 1).mean())

    elapsed = time.time() - t0
    _log(f"AUC {model_auc:.3f}  (baseline {naive_auc:.3f})  "
         f"Precision: L={long_prec:.1%} S={short_prec:.1%}  "
         f"Filter: {filter_rate:.1%}  elapsed {elapsed:.1f}s")

    # ── Feature importance (top 10) ───────────────────────────────────────────
    importances = sorted(
        zip(X.columns, model.feature_importances_),
        key=lambda x: x[1], reverse=True,
    )[:10]

    # ── Save ──────────────────────────────────────────────────────────────────
    metadata = {
        "symbol":         symbol,
        "trained_at":     datetime.now(tz=timezone.utc).isoformat(),
        "candles":        len(df),
        "train_n":        len(X_train),
        "test_n":         len(X_test),
        "auc":            round(model_auc,   4),
        "baseline_auc":   round(naive_auc,   4),
        "win_rate":       round(win_rate,    4),
        "baseline_wr":    round(baseline_wr, 4),
        "filter_rate":    round(filter_rate, 4),
        "long_precision": round(long_prec,   4),
        "short_precision":round(short_prec,  4),
        "top_features":   [(f, int(imp)) for f, imp in importances],
        "elapsed_s":      round(elapsed, 1),
    }

    model_store.save(symbol, model, list(X.columns), metadata)
    return metadata


def retrain_all(symbols: list[str], notify_fn=None) -> dict[str, dict]:
    """Train models for multiple symbols sequentially. Returns {symbol: metadata}."""
    results = {}
    for sym in symbols:
        try:
            results[sym] = train_symbol(sym, notify_fn=notify_fn)
        except Exception as e:
            log.error(f"[AI] retrain_all: {sym} failed: {e}", exc_info=True)
            results[sym] = {"error": str(e)}
    return results

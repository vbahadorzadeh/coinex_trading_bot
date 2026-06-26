#!/usr/bin/env bash
# Install dependencies for the trading bot.
# Run with:  bash install.sh          (system Python, may need --break-system-packages)
#            bash install.sh --venv   (creates .venv and installs there — recommended)
set -e

VENV=0
if [[ "$1" == "--venv" ]]; then
    VENV=1
fi

if [[ $VENV -eq 1 ]]; then
    echo "Creating virtual environment at .venv ..."
    python3 -m venv .venv
    PIP=".venv/bin/pip"
    echo "Done. Remember to update ExecStart in tradingbot.service:"
    echo "  ExecStart=$(pwd)/.venv/bin/python3 bot.py"
else
    PIP="pip3"
    EXTRA="--break-system-packages"
fi

echo ""
echo "Installing base dependencies ..."
$PIP install -r requirements.txt $EXTRA

echo ""
echo "All done. Verify with: python3 verify.py"

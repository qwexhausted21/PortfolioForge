#!/usr/bin/env bash
set -euo pipefail
python -m pip install -r requirements.txt httpx==0.28.1 playwright==1.56.0
python -m playwright install --with-deps chromium
python -m pip check

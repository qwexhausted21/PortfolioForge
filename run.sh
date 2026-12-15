#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

echo "=========================================="
echo "  PortfolioForge — запуск приложения"
echo "=========================================="
echo

echo "[1/4] Проверка Python…"
command -v python3 >/dev/null || { echo "Python 3 не найден. Установите Python 3.11+."; exit 1; }

echo "[2/4] Виртуальное окружение…"
if [ ! -x .venv-linux/bin/python ]; then
    python3 -m venv --system-site-packages .venv-linux
fi

echo "[3/4] Зависимости…"
.venv-linux/bin/python -m pip install -r requirements.txt

echo "[4/4] Настройка .env…"
if [ ! -f .env ]; then
    cp .env.example .env
fi

echo
echo "Запуск PortfolioForge…"
echo "(откроется нативное окно приложения)"
echo
PYWEBVIEW_GUI="${PYWEBVIEW_GUI:-gtk}" .venv-linux/bin/python app.py --port 0

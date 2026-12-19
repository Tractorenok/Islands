#!/bin/bash
# Двойной клик — запустить островок в фоне. Закрыть: правый клик по островку → «Выход».
cd "$(dirname "$0")"
python3 -m pip install --user -q -r requirements.txt
nohup python3 island_mac.py >/dev/null 2>&1 &
echo "Островок запущен. Окно терминала можно закрыть."

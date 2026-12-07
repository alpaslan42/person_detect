#!/bin/bash
# Stop test run, prepare .env, smoke-test the new build.
cd ~/persondet
pkill -INT -f "person_detect.py" ; sleep 2
[ -f .env ] || cp env.example .env
chmod 600 .env
venv/bin/python -m py_compile person_detect.py && echo "compile OK"
echo "--- chatid mode without token:"
venv/bin/python person_detect.py --telegram-chatid 2>&1 | tail -1
echo "--- 15 s run:"
timeout -s INT 15 venv/bin/python person_detect.py 2>&1
echo "--- internet to telegram:"
curl -s -o /dev/null -w "%{http_code}\n" https://api.telegram.org/
echo "--- sudo:"
sudo -n true 2>/dev/null && echo "passwordless sudo OK" || echo "sudo needs password"

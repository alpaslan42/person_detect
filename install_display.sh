#!/bin/bash
# Install detector as a user service + full-screen dashboard on the attached display.
set -e
cd ~/persondet
sed -i 's/\r$//' kiosk.sh persondet.service persondet-kiosk.desktop dashboard.html
chmod +x kiosk.sh
venv/bin/python -m py_compile person_detect.py && echo "compile OK"

pkill -INT -f "person_detect.py" || true
sleep 2

mkdir -p ~/.config/systemd/user ~/.config/autostart
cp persondet.service ~/.config/systemd/user/
cp persondet-kiosk.desktop ~/.config/autostart/
systemctl --user daemon-reload
systemctl --user enable --now persondet.service
sleep 6
systemctl --user --no-pager status persondet.service | sed -n 1,4p
journalctl --user -u persondet --no-pager -n 5 -o cat

echo "--- http:"
curl -s -o /dev/null -w "/ %{http_code}\n" http://localhost:8080/
curl -s http://localhost:8080/api/status | head -c 300; echo

echo "--- launching kiosk on display"
pkill -f "persondet-kiosk" || true
nohup ./kiosk.sh > kiosk.log 2>&1 < /dev/null &
sleep 12
pgrep -af "chromium.*kiosk" | head -2 | cut -c1-120
tail -3 kiosk.log

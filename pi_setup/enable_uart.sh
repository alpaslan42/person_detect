#!/usr/bin/env bash
# Raspberry Pi 4: GPIO14/15 üzerindeki tam UART'ı (PL011) Pixhawk TELEM2 için aç.
#  - Bluetooth UART'tan ayrılır (dtoverlay=disable-bt)
#  - Linux seri konsolu kaldırılır (MAVLink trafiğini bozmasın)
# Sonrasında yeniden başlatın: /dev/serial0 -> ttyAMA0 görünmeli.
# Kullanım: sudo ./enable_uart.sh
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "sudo ile çalıştırın"; exit 1; }
CFG=/boot/firmware/config.txt
CMD=/boot/firmware/cmdline.txt
TS=$(date +%Y%m%d-%H%M%S)
cp "$CFG" "$CFG.bak-$TS"
cp "$CMD" "$CMD.bak-$TS"
sed -i -E 's/console=serial0,[0-9]+ ?//' "$CMD"
grep -q '^enable_uart=1' "$CFG" || printf '\n[all]\nenable_uart=1\ndtoverlay=disable-bt\n' >> "$CFG"
systemctl disable --now hciuart 2>/dev/null || true
echo "Tamam (yedekler: *.bak-$TS). Şimdi: sudo reboot"

#!/usr/bin/env bash
# Arazide kullanılacak telefon hotspot'unu Pi'ye en yüksek öncelikli Wi-Fi olarak ekle.
# Hotspot görünürse Pi ona bağlanır; görünmezse bilinen diğer ağlara döner.
# Kullanım: sudo ./add_hotspot.sh "<SSID>"     (şifre sorulur, ekrana yazılmaz)
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "sudo ile çalıştırın"; exit 1; }
SSID=${1:?SSID verin}
read -rsp "Hotspot şifresi: " PSK; echo
nmcli con delete "hotspot-$SSID" >/dev/null 2>&1 || true
nmcli con add type wifi ifname wlan0 con-name "hotspot-$SSID" ssid "$SSID" \
  wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PSK" \
  connection.autoconnect yes connection.autoconnect-priority 20 \
  802-11-wireless.powersave 2 ipv4.method auto >/dev/null
echo "Eklendi: hotspot-$SSID (öncelik 20). Laptoptan: http://$(hostname).local:8090"

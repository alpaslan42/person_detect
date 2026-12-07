#!/bin/bash
# What is driving the attached display?
loginctl list-sessions --no-legend
for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
  loginctl show-session "$s" -p Name -p Type -p Seat -p State -p Desktop 2>/dev/null | tr '\n' ' '; echo
done
pgrep -a -u "$USER" -f "labwc|wayfire|Xorg|Xwayland|lxsession|pcmanfm" | head
ls /run/user/$(id -u)/ | grep -E "wayland|bus"
command -v chromium chromium-browser firefox wlr-randr 2>/dev/null
cat /sys/class/drm/card*-HDMI-A-*/status 2>/dev/null
ls ~/.config/labwc 2>/dev/null; ls /etc/xdg/labwc 2>/dev/null

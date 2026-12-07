#!/bin/bash
# Show the person-detection dashboard full-screen on the Pi's attached display.
# Close with Alt+F4. Started by ~/.config/autostart/persondet-kiosk.desktop.
URL=http://localhost:8080/
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
export WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-0}

for _ in $(seq 60); do            # wait up to 60 s for the detector's web server
  curl -s -o /dev/null "$URL" && break
  sleep 1
done

exec chromium --kiosk "$URL" \
  --ozone-platform=wayland \
  --user-data-dir="$HOME/.cache/persondet-kiosk" \
  --noerrdialogs --disable-infobars --disable-session-crashed-bubble \
  --no-first-run --password-store=basic --lang=tr --disable-features=Translate,TranslateUI

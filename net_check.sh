#!/bin/bash
# Which notification endpoints are reachable from this network?
for u in https://api.telegram.org https://ntfy.sh https://discord.com/api https://hooks.slack.com \
         https://api.pushover.net https://api.callmebot.com https://graph.facebook.com \
         https://www.googleapis.com https://api.twilio.com; do
  c=$(curl -s -m 8 -o /dev/null -w "%{http_code}" "$u")
  printf "%-32s %s\n" "$u" "$([ "$c" = "000" ] && echo ENGELLI/ULASILAMIYOR || echo "OK ($c)")"
done
for hp in smtp.gmail.com:587 smtp.office365.com:587 smtp.yandex.com:465; do
  h=${hp%:*}; p=${hp#*:}
  timeout 6 bash -c "</dev/tcp/$h/$p" 2>/dev/null && r=OK || r=ENGELLI/ULASILAMIYOR
  printf "%-32s %s\n" "smtp $hp" "$r"
done

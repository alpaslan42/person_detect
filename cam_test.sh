#!/bin/bash
# Diagnose webcam streaming: does a given frame-rate request deliver frames?
D=/dev/video0
try() {
  local t0=$(date +%s.%N)
  local out
  out=$(timeout 8 v4l2-ctl -d $D --set-fmt-video=width=320,height=240,pixelformat=YUYV --set-parm=$2 \
        --stream-mmap --stream-count=10 --stream-to=/dev/null 2>&1)
  local n=$(echo -n "$out" | tr -cd '<' | wc -c)
  printf "%-22s frames=%2d  t=%.1fs\n" "$1" "$n" "$(echo "$(date +%s.%N) - $t0" | bc)"
}
v4l2-ctl -d $D -c power_line_frequency=1
for dyn in 0 1; do
  v4l2-ctl -d $D -c exposure_dynamic_framerate=$dyn
  for f in 30 15 10 5; do try "dyn=$dyn fps=$f" $f; done
done

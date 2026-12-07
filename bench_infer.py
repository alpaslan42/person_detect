"""Pure inference-time benchmark (no camera) for the ONNX models in ./models."""
import glob
import sys
import time

import numpy as np

sys.path.insert(0, ".")
from person_detect import YoloPersonDetector  # noqa: E402

img = (np.random.rand(240, 320, 3) * 255).astype("uint8")
for path in sorted(glob.glob("models/*.onnx")):
    for th in (4, 2):
        d = YoloPersonDetector(path, threads=th)
        for _ in range(3):
            d.detect(img)
        n = 20
        t = time.perf_counter()
        for _ in range(n):
            d.detect(img)
        print(f"{path} threads={th}: {(time.perf_counter() - t) / n * 1000:.0f} ms/inference")

"""Use visible ink to center a precomputed colored facial diagram on a white 640px canvas."""
import cv2
import numpy as np
from PIL import Image


def standardize_diagram(image):
    rgb = np.asarray(image.convert("RGB"))
    hi = rgb.max(2).astype(np.int16)
    lo = rgb.min(2).astype(np.int16)
    mask = ((hi - lo >= 33) & (lo < 225)).astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(mask, connectivity=8)[2][1:]
    components = stats[stats[:, 4] >= max(3, mask.size * 0.000012)]
    if len(components) == 0:
        raise ValueError("No colored facial diagram found")
    x, y = components[:, :2].min(0)
    right, bottom = (components[:, :2] + components[:, 2:4]).max(0)
    box = tuple(map(int, (x, y, right, bottom)))
    width, height = right - x, bottom - y
    scale = 480 / max(width, height)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    resized = image.convert("RGB").crop(box).resize(size, Image.Resampling.BILINEAR)
    left, top = ((640 - side) // 2 for side in size)
    out = Image.new("RGB", (640, 640), "white")
    out.paste(resized, (left, top))
    return out, box, (left, top, left + size[0], top + size[1])

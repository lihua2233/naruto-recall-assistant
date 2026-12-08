"""Independent 0–9 glyph verification for the white, outlined server labels.

Templates come from labelled game screenshots, not from OCR predictions.
Only complete, separated glyphs with an unambiguous match are accepted.
"""
import cv2
import numpy as np


def split_digits(image, threshold=165):
    mask = ((image.min(axis=2) > threshold) &
            (np.ptp(image.astype(np.int16), axis=2) < 45)).astype(np.uint8) * 255
    _, components, stats, _ = cv2.connectedComponentsWithStats(mask)
    glyphs = []
    for index, (x, y, width, height, area) in enumerate(stats[1:], 1):
        if height < 16 or width < 3 or area < 25:
            continue
        if height > 39 or width > 30:
            return []
        # A severed edge may turn 4 into 1. Never classify an edge fragment.
        if x <= 0 or x + width >= image.shape[1] or y <= 0 or y + height >= image.shape[0]:
            return []
        glyph = (components[y:y+height, x:x+width] == index).astype(np.uint8) * 255
        scaled_width = round(width * 28 / height)
        if scaled_width > 28:
            return []
        normalized = np.zeros((32, 32), np.uint8)
        pad = (32 - scaled_width) // 2
        normalized[2:30, pad:pad+scaled_width] = cv2.resize(
            glyph, (scaled_width, 28), interpolation=cv2.INTER_AREA)
        glyphs.append((x, y, width, height, normalized, index))
    glyphs.sort(key=lambda item: item[0])
    if not 1 <= len(glyphs) <= 5:
        return []
    # All digits belong to a single baseline, with comparable heights.
    if max(g[3] for g in glyphs) > 1.3 * min(g[3] for g in glyphs):
        return []
    if max(g[1]+g[3] for g in glyphs) - min(g[1]+g[3] for g in glyphs) > 5:
        return []
    return glyphs


class CardDigits:
    def __init__(self, path):
        with np.load(path, allow_pickle=False) as data:
            self.templates = data['templates'].astype(np.float32) / 255
            self.labels = data['labels']
        self.indices = [np.flatnonzero(self.labels == str(d)) for d in range(10)]
        if any(len(indices) == 0 for indices in self.indices):
            raise ValueError('区服数字模板不完整')

    def read(self, image):
        """Return (number, clean text image), or None if any digit is uncertain."""
        readings = []
        for threshold in (165, 185):
            glyphs = split_digits(image, threshold)
            if not glyphs:
                return None
            if threshold == 165:
                line_glyphs = glyphs
            digits = []
            for _, _, _, _, glyph, _ in glyphs:
                value = glyph.astype(np.float32) / 255
                scores = (np.minimum(value, self.templates).sum(axis=(1, 2)) /
                          np.maximum(value, self.templates).sum(axis=(1, 2)))
                by_digit = np.array([scores[indices].max() for indices in self.indices])
                order = np.argsort(by_digit)
                if by_digit[order[-1]] < .72 or by_digit[order[-1]] - by_digit[order[-2]] < .10:
                    return None
                digits.append(str(order[-1]))
            text = ''.join(digits)
            if text.startswith('0') or not 1 <= int(text) <= 99999:
                return None
            readings.append(text)
        if readings[0] != readings[1]:
            return None
        # Reconstruct a clean line for the independent text recognition model.
        # Keep spacing and glyph shapes; do not render the predicted digits.
        mask = ((image.min(axis=2) > 165) &
                (np.ptp(image.astype(np.int16), axis=2) < 45))
        # Keep the actual strokes and their spacing, including marks between
        # glyphs. The card border must stay outside the OCR line.
        clean = np.where(mask, 0, 255).astype(np.uint8)
        x0 = max(0, min(g[0] for g in line_glyphs) - 1)
        x1 = min(image.shape[1], max(g[0] + g[2] for g in line_glyphs) + 1)
        y0, y1 = min(g[1] for g in line_glyphs), max(g[1]+g[3] for g in line_glyphs)
        clean = cv2.copyMakeBorder(clean[max(0,y0-1):y1+1, x0:x1], 4, 4, 5, 5,
                                   cv2.BORDER_CONSTANT, value=255)
        return int(readings[0]), cv2.cvtColor(clean, cv2.COLOR_GRAY2BGR)



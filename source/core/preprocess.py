"""Pillow and OpenCV image preprocessing helpers."""

from __future__ import annotations

from typing import Any


MAX_OCR_DIMENSION = 1600


def resize_for_ocr(image: Any, max_dimension: int = MAX_OCR_DIMENSION) -> Any:
    """Downscale an image so neither dimension exceeds max_dimension."""
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("Local OCR dependency 'opencv-python-headless' is not installed") from exc

    height, width = image.shape[:2]
    longest_side = max(height, width)
    if longest_side <= max_dimension:
        return image

    scale = max_dimension / float(longest_side)
    resized_width = max(1, int(round(width * scale)))
    resized_height = max(1, int(round(height * scale)))
    return cv2.resize(
        image,
        (resized_width, resized_height),
        interpolation=cv2.INTER_AREA,
    )

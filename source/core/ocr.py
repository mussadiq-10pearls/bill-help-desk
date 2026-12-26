"""Local OCR wrapper using rapidocr-onnxruntime and sorted line extraction."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Any

from .preprocess import resize_for_ocr


class OCRError(RuntimeError):
    """Raised when an image cannot be decoded or OCR yields no text."""


@dataclass(frozen=True)
class OCRLine:
    text: str
    box: tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]
    confidence: float


_OCR_ENGINE = None


def get_ocr_engine() -> Any:
    """Lazy-load one RapidOCR instance with a bounded ONNX Runtime thread pool."""
    global _OCR_ENGINE
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE

    try:
        from rapidocr_onnxruntime import RapidOCR
        import rapidocr_onnxruntime.utils as rapidocr_utils
    except ImportError as exc:
        raise OCRError("Local OCR dependency 'rapidocr-onnxruntime' is not installed") from exc

    original_session_options = rapidocr_utils.SessionOptions

    def configured_session_options() -> Any:
        options = original_session_options()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        return options

    rapidocr_utils.SessionOptions = configured_session_options
    _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _deskew(image: Any) -> Any:
    try:
        import cv2
    except ImportError as exc:
        raise OCRError("Local OCR dependency 'opencv-python-headless' is not installed") from exc
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    points = cv2.findNonZero(cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1])
    if points is None:
        return image
    rect = cv2.minAreaRect(points)
    angle = rect[-1]
    if angle < -45:
        angle = 90 + angle
    if abs(angle) < 0.5:
        return image
    height, width = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    return cv2.warpAffine(
        image,
        matrix,
        (width, height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )


def preprocess_image(image_path: str | Path) -> Any:
    try:
        import cv2
    except ImportError as exc:
        raise OCRError("Local OCR dependency 'opencv-python-headless' is not installed") from exc
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise OCRError(f"Unreadable image: {image_path}")
    image = resize_for_ocr(image)
    image = _deskew(image)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    denoised = cv2.fastNlMeansDenoising(gray, h=10)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return clahe.apply(denoised)


def ocr_image_raw(image_path: str | Path) -> list[OCRLine]:
    """Run OCR and return sorted individual detections without line merging."""
    processed = preprocess_image(image_path)
    result, _ = get_ocr_engine()(processed)
    if not result:
        raise OCRError(f"No readable text found in {image_path}")

    detections: list[OCRLine] = []
    for item in result:
        box = item[0]
        text = str(item[1]).strip()
        confidence = float(item[2]) if len(item) > 2 else 0.0
        if text:
            normalized_box = tuple((float(point[0]), float(point[1])) for point in box)
            if len(normalized_box) == 4:
                detections.append(OCRLine(text=text, box=normalized_box, confidence=confidence))

    if not detections:
        raise OCRError(f"No readable text found in {image_path}")

    detections.sort(key=lambda line: (
        sum(point[1] for point in line.box) / 4,
        sum(point[0] for point in line.box) / 4,
    ))
    return detections


def ocr_image(image_path: str | Path) -> list[OCRLine]:
    """Run RapidOCR and sort detections into readable top-to-bottom lines."""
    detections = ocr_image_raw(image_path)

    merged: list[OCRLine] = []
    for line in detections:
        if not merged:
            merged.append(line)
            continue

        previous = merged[-1]
        previous_y = sum(point[1] for point in previous.box) / 4
        line_y = sum(point[1] for point in line.box) / 4
        heights = [
            abs(previous.box[2][1] - previous.box[1][1]),
            abs(line.box[2][1] - line.box[1][1]),
        ]

        if abs(previous_y - line_y) <= max(heights) * 0.55:
            left = previous if min(point[0] for point in previous.box) <= min(point[0] for point in line.box) else line
            right = line if left is previous else previous
            combined = OCRLine(
                text=f"{left.text} {right.text}",
                box=(
                    (min(previous.box[0][0], line.box[0][0]), min(previous.box[0][1], line.box[0][1])),
                    (max(previous.box[1][0], line.box[1][0]), max(previous.box[1][1], line.box[1][1])),
                    (max(previous.box[2][0], line.box[2][0]), max(previous.box[2][1], line.box[2][1])),
                    (min(previous.box[3][0], line.box[3][0]), min(previous.box[3][1], line.box[3][1])),
                ),
                confidence=min(previous.confidence, line.confidence),
            )
            merged[-1] = combined
        else:
            merged.append(line)
    return merged


def lines_to_text(lines: Iterable[OCRLine] | Iterable[str]) -> str:
    return "\n".join(line.text if isinstance(line, OCRLine) else str(line) for line in lines)

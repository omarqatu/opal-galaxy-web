"""Local face detection (the hybrid arm of the comparison).

OpenCV's YuNet is small, CPU-only and runs entirely on this machine, so it
costs nothing per image and sends nothing anywhere. If it finds the faces that
matter, the privacy question changes shape completely: redact locally first,
and the external model never sees an unredacted face.

It detects faces only. Licence plates, badges and documents still need the
remote model, so this is a *hybrid* arm, not a replacement. The runner
combines the two when the strategy asks for it.

Neither opencv nor the model file is installed in this session: both are listed
as optional in requirements-benchmark.txt, and the model weights must be
fetched from the OpenCV Zoo, which needs an outbound host allowance. The
import is deferred so the rest of the harness runs without it.
"""
from __future__ import annotations

import time
from pathlib import Path

from PIL import Image

from .base import Detection, ProviderResult, TileGeometry

MODEL_FILENAME = "face_detection_yunet_2023mar.onnx"
MODEL_SOURCE = ("https://github.com/opencv/opencv_zoo/raw/main/models/"
                "face_detection_yunet/face_detection_yunet_2023mar.onnx")


class YuNetProvider:
    """CPU face detector. Reports faces only; never bills."""

    bills = False
    name = "local-yunet"

    def __init__(self, model_path: str | Path | None = None, *,
                 score_threshold: float = 0.6, nms_threshold: float = 0.3):
        try:
            import cv2
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "opencv-python-headless is not installed. It is optional and listed, "
                "commented out, in benchmark/requirements-benchmark.txt."
            ) from exc
        path = Path(model_path or Path(__file__).resolve().parents[2] / "models" / MODEL_FILENAME)
        if not path.exists():
            raise RuntimeError(
                f"YuNet weights not found at {path}. Download from {MODEL_SOURCE} "
                "(needs an outbound allowance for github.com)."
            )
        self._cv2 = cv2
        self._detector = cv2.FaceDetectorYN.create(
            str(path), "", (320, 320), score_threshold, nms_threshold, 5000)

    def detect(self, tile: Image.Image, *, pass_name: str = "analysis",
               geometry: TileGeometry | None = None) -> ProviderResult:
        import numpy as np

        started = time.perf_counter()
        frame = np.asarray(tile.convert("RGB"))[:, :, ::-1].copy()   # RGB -> BGR
        height, width = frame.shape[:2]
        self._detector.setInputSize((width, height))
        _, faces = self._detector.detect(frame)
        detections = []
        for face in (faces if faces is not None else []):
            x, y, w, h = face[:4]
            detections.append(Detection(
                "face", (float(x), float(y), float(x + w), float(y + h)),
                confidence=float(face[-1])))
        return ProviderResult(detections=detections, seconds=time.perf_counter() - started)

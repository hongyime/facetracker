"""Unit tests for face detector module (current src API)."""

import pytest
import numpy as np
from types import SimpleNamespace
from unittest.mock import patch
from src.engine.detector import FaceDetector, FaceDetectionResult


def mock_face(bbox, det_score=0.95):
    return SimpleNamespace(
        bbox=np.array(bbox, dtype=np.float32),
        det_score=det_score,
        kps=np.zeros((5, 2), dtype=np.float32),
        embedding=np.random.rand(512).astype(np.float32),
    )


class TestFaceDetector:
    @pytest.fixture
    def detector(self):
        with patch('src.engine.detector.FaceAnalysis'):
            return FaceDetector()

    def test_detector_initialization(self, detector):
        assert detector is not None
        assert detector.MIN_AREA_RATIO == 0.05
        assert detector.MIN_LAPLACIAN_VARIANCE == 100
        assert detector.MIN_CONFIDENCE == 0.5

    def test_compute_laplacian_variance(self, detector):
        sharp_image = np.random.randint(0, 255, (100, 100, 3), dtype=np.uint8)
        variance = detector.quality_scorer.compute_laplacian_variance(sharp_image)
        assert variance >= 0
        blurry_image = np.ones((100, 100, 3), dtype=np.uint8) * 128
        variance_blurry = detector.quality_scorer.compute_laplacian_variance(blurry_image)
        assert variance_blurry < variance or variance_blurry == 0

    def test_filter_by_area(self, detector):
        # Area filtering now lives inside detect(): 25% face passes, 1% fails.
        image = np.random.randint(0, 255, (100, 100, 3), dtype=np.uint8)
        detector.app.get.return_value = [mock_face([25, 25, 75, 75])]
        assert len(detector.detect(image)) == 1
        detector.app.get.return_value = [mock_face([45, 45, 55, 55])]
        assert len(detector.detect(image)) == 0

    def test_filter_by_laplacian(self, detector):
        # Sharpness filtering inside detect(): uniform crop is rejected.
        image = np.ones((200, 200, 3), dtype=np.uint8) * 128
        detector.app.get.return_value = [mock_face([50, 50, 150, 150])]
        assert len(detector.detect(image)) == 0
        sharp = np.random.randint(0, 255, (200, 200, 3), dtype=np.uint8)
        assert len(detector.detect(sharp)) == 1

    def test_detect_faces_single_face(self, detector):
        test_image = np.random.randint(0, 255, (200, 200, 3), dtype=np.uint8)
        detector.app.get.return_value = [mock_face([50, 50, 150, 150])]
        results = detector.detect(test_image)
        assert len(results) == 1
        assert isinstance(results[0], FaceDetectionResult)

    def test_detect_faces_no_faces(self, detector):
        test_image = np.random.randint(0, 255, (200, 200, 3), dtype=np.uint8)
        detector.app.get.return_value = []
        assert len(detector.detect(test_image)) == 0

    def test_detect_faces_multiple_faces(self, detector):
        test_image = np.random.randint(0, 255, (300, 300, 3), dtype=np.uint8)
        detector.app.get.return_value = [
            mock_face([10, 10, 110, 110], 0.9),
            mock_face([150, 150, 250, 250], 0.85),
        ]
        results = detector.detect(test_image)
        assert len(results) == 2

    def test_detect_faces_low_confidence_filtered(self, detector):
        test_image = np.random.randint(0, 255, (200, 200, 3), dtype=np.uint8)
        detector.app.get.return_value = [mock_face([50, 50, 150, 150], 0.3)]
        assert len(detector.detect(test_image)) == 0

    def test_detection_result_bbox_area(self):
        result = FaceDetectionResult(
            bbox=np.array([10, 10, 60, 60]),
            landmark=np.zeros((5, 2)),
            confidence=0.9,
            quality_score=0.8,
            area_ratio=0.25,
            laplacian_variance=500.0,
        )
        x1, y1, x2, y2 = result.bbox
        assert (x2 - x1) * (y2 - y1) == 2500
        assert result.to_dict()["bbox"] == [10, 10, 60, 60]

    def test_detection_result_center_point(self):
        result = FaceDetectionResult(
            bbox=np.array([10, 10, 60, 60]),
            landmark=np.zeros((5, 2)),
            confidence=0.9,
            quality_score=0.8,
            area_ratio=0.25,
            laplacian_variance=500.0,
        )
        x1, y1, x2, y2 = result.bbox
        assert (x1 + x2) / 2 == 35
        assert (y1 + y2) / 2 == 35

    def test_detect_with_quality_scores(self, detector):
        test_image = np.random.randint(0, 255, (200, 200, 3), dtype=np.uint8)
        detector.app.get.return_value = [mock_face([50, 50, 150, 150], 0.95)]
        results = detector.detect(test_image)
        assert len(results) == 1
        assert results[0].quality_score > 0
        assert results[0].confidence == 0.95
        assert results[0].embedding is not None
        assert abs(np.linalg.norm(results[0].embedding) - 1.0) < 1e-5

    def test_detect_handles_grayscale_images(self, detector):
        grayscale_image = np.random.randint(0, 255, (200, 200), dtype=np.uint8)
        detector.app.get.return_value = []
        assert detector.detect(grayscale_image) == []

    def test_detect_handles_rgba_images(self, detector):
        rgba_image = np.random.randint(0, 255, (200, 200, 4), dtype=np.uint8)
        detector.app.get.return_value = []
        assert detector.detect(rgba_image) == []

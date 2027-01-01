"""Unit tests for quality scoring module (current src API).

Current semantics vs the stale suite:
- QualityScorer() takes weights, not a config object.
- compute_normalized_area caps at 20% of image: ratio/0.2, so a 9% face
  scores 0.45 (not 0.09) and a full-frame face scores 1.0.
- compute_quality_score(laplacian, normalized_area, confidence).
- evaluate_face/QualityMetrics -> score_face() returning a dict.
- is_acceptable_quality(metrics, threshold) -> is_acceptable(score, min_score).
"""

import pytest
import numpy as np
from src.engine.quality import QualityScorer


class TestQualityScorer:
    @pytest.fixture
    def scorer(self):
        return QualityScorer()

    def test_scorer_initialization(self, scorer):
        assert scorer is not None
        assert scorer.laplacian_weight == 0.4
        assert scorer.area_weight == 0.3
        assert scorer.confidence_weight == 0.3

    def test_compute_laplacian_variance_sharp_image(self, scorer):
        sharp_image = np.random.randint(0, 255, (100, 100, 3), dtype=np.uint8)
        variance = scorer.compute_laplacian_variance(sharp_image)
        assert variance >= 0
        assert isinstance(variance, float)

    def test_compute_laplacian_variance_blurry_image(self, scorer):
        blurry_image = np.ones((100, 100, 3), dtype=np.uint8) * 128
        assert scorer.compute_laplacian_variance(blurry_image) < 10.0

    def test_compute_laplacian_variance_grayscale(self, scorer):
        grayscale_image = np.random.randint(0, 255, (100, 100), dtype=np.uint8)
        assert scorer.compute_laplacian_variance(grayscale_image) >= 0

    def test_compute_normalized_area(self, scorer):
        # 300x300 in 1000x1000 = 9% of image -> 0.09/0.2 = 0.45
        normalized = scorer.compute_normalized_area(
            np.array([200, 200, 500, 500]), (1000, 1000))
        assert abs(normalized - 0.45) < 0.001

    def test_compute_normalized_area_small_face(self, scorer):
        # 1% of image -> 0.01/0.2 = 0.05
        normalized = scorer.compute_normalized_area(
            np.array([450, 450, 550, 550]), (1000, 1000))
        assert abs(normalized - 0.05) < 0.001

    def test_compute_normalized_area_large_face(self, scorer):
        # ~50% of image caps at 1.0
        normalized = scorer.compute_normalized_area(
            np.array([0, 0, 707, 707]), (1000, 1000))
        assert normalized == 1.0

    def test_compute_quality_score_high_quality(self, scorer):
        score = scorer.compute_quality_score(500.0, 0.75, 0.95)
        assert 0.0 <= score <= 1.0
        assert score > 0.7

    def test_compute_quality_score_low_quality_blurry(self, scorer):
        score = scorer.compute_quality_score(50.0, 0.75, 0.95)
        assert 0.0 <= score <= 1.0
        assert score < 0.6

    def test_compute_quality_score_low_quality_small(self, scorer):
        score = scorer.compute_quality_score(500.0, 0.1, 0.95)
        assert 0.0 <= score <= 1.0
        assert score < 0.8
        assert score < scorer.compute_quality_score(500.0, 0.75, 0.95)

    def test_compute_quality_score_both_poor(self, scorer):
        score = scorer.compute_quality_score(50.0, 0.1, 0.5)
        assert 0.0 <= score <= 1.0
        assert score < 0.3

    def test_evaluate_face_complete(self, scorer):
        image = np.random.randint(0, 255, (500, 500, 3), dtype=np.uint8)
        metrics = scorer.score_face(image, np.array([100, 100, 300, 300]), 0.9)
        assert isinstance(metrics, dict)
        assert metrics["laplacian_variance"] >= 0
        assert 0.0 <= metrics["normalized_area"] <= 1.0
        assert 0.0 <= metrics["quality_score"] <= 1.0
        assert metrics["confidence"] == 0.9

    def test_evaluate_face_with_crop_margin(self, scorer):
        # No margin parameter in current API; score_face crops exactly to bbox.
        image = np.random.randint(0, 255, (500, 500, 3), dtype=np.uint8)
        metrics = scorer.score_face(image, np.array([200, 200, 300, 300]), 0.9)
        assert isinstance(metrics, dict)
        assert metrics["quality_score"] > 0

    def test_quality_metrics_dataclass(self, scorer):
        # QualityMetrics dataclass replaced by score_face dict.
        image = np.random.randint(0, 255, (500, 500, 3), dtype=np.uint8)
        metrics = scorer.score_face(image, np.array([100, 100, 300, 300]), 0.75)
        assert set(metrics) == {"laplacian_variance", "normalized_area",
                                "confidence", "quality_score"}

    def test_is_acceptable_quality_high_threshold(self, scorer):
        assert scorer.is_acceptable(0.8, min_score=0.7) is True
        assert scorer.is_acceptable(0.8, min_score=0.9) is False

    def test_is_acceptable_quality_medium_threshold(self, scorer):
        assert scorer.is_acceptable(0.6, min_score=0.5) is True
        assert scorer.is_acceptable(0.3, min_score=0.5) is False

    def test_laplacian_variance_edge_cases(self, scorer):
        zero_image = np.zeros((50, 50, 3), dtype=np.uint8)
        assert scorer.compute_laplacian_variance(zero_image) >= 0
        max_image = np.ones((50, 50, 3), dtype=np.uint8) * 255
        assert scorer.compute_laplacian_variance(max_image) >= 0

    def test_normalized_area_edge_cases(self, scorer):
        assert scorer.compute_normalized_area(
            np.array([50, 50, 50, 50]), (100, 100)) == 0.0
        assert scorer.compute_normalized_area(
            np.array([0, 0, 100, 100]), (100, 100)) == 1.0

    def test_compute_quality_score_weights(self, scorer):
        score_large = scorer.compute_quality_score(300.0, 1.0, 0.9)
        score_small = scorer.compute_quality_score(300.0, 0.25, 0.9)
        assert score_large >= score_small

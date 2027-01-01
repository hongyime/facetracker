"""Integration tests for the face processing pipeline (current src API).

Current design vs the stale suite:
- PipelineProcessor(db, faiss_index, thumbnail_cache_path, use_onedrive)
  with process_file(Path, session) -> ProcessingResult(status, ...).
  No process_image/process_video/search_faces/get_stats.
- FAISS writes go through the faiss_outbox table (enqueue_face) in the
  same DB transaction; processor never calls faiss_index.add().
- OneDrive via processor.onedrive.process_file()/revert_to_online_only().
Detector/tracker are stubbed at the processor boundary (no InsightFace
model download); image reading, thumbnailing, hashing, outbox enqueue
and result accounting run for real. DB session is a mock (Postgres-only
models); query().filter().first() returns None (new file).
"""

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest
from PIL import Image

from src.config import Settings
from src.engine.detector import FaceDetectionResult
from src.pipeline.processor import PipelineProcessor
from src.storage.faiss_index import BatchedFAISSIndex
from src.storage.outbox import FaissOutbox, deserialize_embedding


def fake_detection():
    result = FaceDetectionResult(
        bbox=np.array([100, 100, 300, 300]),
        landmark=np.zeros((5, 2)),
        confidence=0.95,
        quality_score=0.9,
        area_ratio=0.16,
        laplacian_variance=500.0,
    )
    result.embedding = np.random.rand(512).astype(np.float32)
    result.embedding /= np.linalg.norm(result.embedding)
    return result


class TestPipelineIntegration:
    @pytest.fixture
    def mock_session(self):
        session = Mock()
        session.query.return_value.filter.return_value.first.return_value = None
        return session

    @pytest.fixture
    def mock_faiss(self):
        index = Mock(spec=BatchedFAISSIndex)
        index.add = Mock(return_value=0)
        index.search = Mock(return_value=[])
        index.contains = Mock(return_value=False)
        return index

    @pytest.fixture
    def processor(self, tmp_path, mock_faiss):
        detector = Mock()
        detector.detect = Mock(return_value=[fake_detection()])
        tracker = Mock()
        tracker.update = Mock(return_value=[
            SimpleNamespace(track_id=1, bbox=np.array([100, 100, 300, 300]))])
        with patch('src.pipeline.processor.FaceDetector', return_value=detector), \
             patch('src.pipeline.processor.FaceTracker', return_value=tracker):
            proc = PipelineProcessor(
                db=Mock(),
                faiss_index=mock_faiss,
                thumbnail_cache_path=tmp_path / "thumbnails",
                use_onedrive=False,
            )
        proc._detector_stub = detector
        return proc

    @staticmethod
    def make_image(path: Path):
        Image.fromarray(
            np.random.randint(0, 255, (500, 500, 3), dtype=np.uint8)).save(path)
        return path

    def test_process_single_image(self, processor, mock_session, tmp_path):
        image_path = self.make_image(tmp_path / "test_face.jpg")
        result = processor.process_file(image_path, session=mock_session)
        assert result.status == "success"
        assert result.faces_detected == 1
        assert result.faces_processed == 1
        assert result.width == 500 and result.height == 500

    def test_process_multiple_images_batch(self, processor, mock_session, tmp_path):
        results = []
        for i in range(10):
            path = self.make_image(tmp_path / f"test_face_{i}.jpg")
            results.append(processor.process_file(path, session=mock_session))
        assert len(results) == 10
        assert all(r.status == "success" for r in results)

    def test_embeddings_added_to_faiss(self, processor, mock_session, mock_faiss, tmp_path):
        # Embeddings reach FAISS via outbox rows, not direct index.add().
        image_path = self.make_image(tmp_path / "test_face.jpg")
        processor.process_file(image_path, session=mock_session)
        mock_faiss.add.assert_not_called()
        outbox_rows = [c.args[0] for c in mock_session.add.call_args_list
                       if isinstance(c.args[0], FaissOutbox)]
        assert len(outbox_rows) == 1
        embedding = deserialize_embedding(outbox_rows[0].embedding)
        assert embedding.shape == (512,)

    def test_faces_saved_to_database(self, processor, mock_session, tmp_path):
        image_path = self.make_image(tmp_path / "test_face.jpg")
        processor.process_file(image_path, session=mock_session)
        assert mock_session.add.called
        assert mock_session.commit.called

    def test_search_returns_correct_results(self, tmp_path):
        # Search lives on BatchedFAISSIndex, not the processor.
        config = Settings(face_storage_root=str(tmp_path),
                          faiss_staging_size=100, faiss_index_type="HNSW64")
        index = BatchedFAISSIndex(config)
        embeddings = [np.random.rand(512).astype(np.float32) for _ in range(5)]
        for i, emb in enumerate(embeddings):
            index.add(emb, f"face_{i:03d}")
        index.force_merge()
        results = index.search(embeddings[0], k=5)
        assert results
        assert results[0][0] == "face_000"

    def test_thumbnail_generation(self, processor, mock_session, tmp_path):
        image_path = self.make_image(tmp_path / "test_face.jpg")
        result = processor.process_file(image_path, session=mock_session)
        assert result.status == "success"
        face, _emb = result.face_objects[0]
        thumb = processor.thumbnail_cache_path / face.thumbnail_path
        assert thumb.exists()

    def test_error_handling_invalid_image(self, processor, mock_session):
        result = processor.process_file(
            Path("/nonexistent/path/image.jpg"), session=mock_session)
        assert result.status == "failed"
        assert result.faces_processed == 0

    def test_heic_image_processing(self, processor, mock_session, tmp_path):
        heic_path = tmp_path / "test.heic"
        heic_path.write_bytes(b"mock_heic_content")
        with patch.object(processor.image_reader, 'read',
                          return_value=np.random.randint(
                              0, 255, (500, 500, 3), dtype=np.uint8)):
            result = processor.process_file(heic_path, session=mock_session)
        assert result.status == "success"
        assert result.faces_processed == 1

    def test_video_frame_extraction(self, processor, mock_session, tmp_path):
        video_path = tmp_path / "test.mp4"
        video_path.write_bytes(b"mock_video_content")
        frames = [(np.random.randint(0, 255, (500, 500, 3), dtype=np.uint8), float(i))
                  for i in range(2)]
        with patch.object(processor.video_reader, 'read_frames',
                          return_value=iter(frames)):
            result = processor.process_file(video_path, session=mock_session)
        assert result.status == "success"
        assert result.is_video is True
        assert result.video_frames_processed == 2
        assert result.track_count == 1
        assert result.faces_processed == 1

    def test_ondrive_file_handling(self, processor, mock_session, tmp_path):
        downloaded = self.make_image(tmp_path / "downloaded.jpg")
        processor.onedrive = Mock()
        processor.onedrive.process_file = Mock(return_value=(str(downloaded), True))
        processor.onedrive.revert_to_online_only = Mock(return_value=True)
        # _save_image_record stats result.file_path, so the placeholder
        # path must exist locally (true on the Windows host).
        placeholder = self.make_image(tmp_path / "placeholder.jpg")
        result = processor.process_file(placeholder, session=mock_session)
        processor.onedrive.process_file.assert_called_once()
        assert result.status == "success"

    def test_ondrive_revert_after_processing(self, processor, mock_session, tmp_path):
        downloaded = self.make_image(tmp_path / "downloaded.jpg")
        processor.onedrive = Mock()
        processor.onedrive.process_file = Mock(return_value=(str(downloaded), True))
        processor.onedrive.revert_to_online_only = Mock(return_value=True)
        placeholder = self.make_image(tmp_path / "placeholder.jpg")
        processor.process_file(placeholder, session=mock_session)
        processor.onedrive.revert_to_online_only.assert_called_once_with(
            str(placeholder))

    def test_pipeline_statistics_tracking(self, processor, mock_session, tmp_path):
        # No get_stats(); per-file ProcessingResult carries the counters.
        total_faces = 0
        for i in range(5):
            path = self.make_image(tmp_path / f"test_{i}.jpg")
            result = processor.process_file(path, session=mock_session)
            assert result.processing_time >= 0
            total_faces += result.faces_processed
        assert total_faces == 5

    def test_concurrent_processing_safety(self, processor, tmp_path):
        results = []

        def process_image_thread(image_num):
            path = self.make_image(tmp_path / f"concurrent_{image_num}.jpg")
            session = Mock()
            session.query.return_value.filter.return_value.first.return_value = None
            results.append(processor.process_file(path, session=session))

        threads = [threading.Thread(target=process_image_thread, args=(i,))
                   for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(results) == 5
        assert all(r.status == "success" for r in results)

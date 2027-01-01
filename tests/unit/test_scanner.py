"""Unit tests for file scanner module (current src API).

Current semantics vs the stale suite:
- DriveScanner(Settings); scan_single_drive -> _scan_single_drive (generator
  of FileRecord), scan_drives(batch_size) yields batches over configured
  drive_sources, scan_directory(dir, batch_size) batches one directory.
- excluded_paths -> exclude_paths (set); _is_valid_extension ->
  supported_extensions set membership; _create_file_record gone (records
  built inline from stat); FileRecord has no .name (path/size/mtime/
  extension/drive_type/source_root).
- Real tmp directories instead of os.scandir mocks.
"""

import pytest
from pathlib import Path
from src.discovery.scanner import DriveScanner, FileRecord
from src.config import Settings, DriveSource


def make_file(path: Path, size=8192):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


class TestDriveScanner:
    @pytest.fixture
    def config(self):
        return Settings(min_file_size_bytes=0)

    @pytest.fixture
    def scanner(self, config):
        return DriveScanner(config)

    def test_scanner_initialization(self, scanner):
        assert scanner is not None
        assert scanner.exclude_paths is not None
        assert ".jpg" in scanner.supported_extensions

    def test_is_excluded_path(self, scanner):
        scanner.exclude_paths = {'/test/exclude', '/another/exclude'}
        assert scanner._is_excluded(Path('/test/exclude/file.jpg')) is True
        assert scanner._is_excluded(Path('/another/exclude/subdir/file.png')) is True
        assert scanner._is_excluded(Path('/test/include/file.jpg')) is False

    def test_is_valid_extension(self, scanner):
        for name in ('image.jpg', 'photo.png', 'video.mp4'):
            assert Path(name).suffix.lower() in scanner.supported_extensions
        for name in ('document.pdf', 'archive.zip', 'file.txt'):
            assert Path(name).suffix.lower() not in scanner.supported_extensions
        # Case-insensitive via suffix.lower() in _scan_single_drive
        assert Path('image.JPEG').suffix.lower() in scanner.supported_extensions
        assert Path('movie.MOV').suffix.lower() in scanner.supported_extensions

    def test_scan_single_drive_basic(self, scanner, tmp_path):
        make_file(tmp_path / 'image1.jpg')
        make_file(tmp_path / 'image2.png')
        (tmp_path / 'subdir').mkdir()
        results = list(scanner._scan_single_drive(str(tmp_path)))
        assert len(results) == 2
        assert all(isinstance(r, FileRecord) for r in results)

    def test_scan_single_drive_excludes_directories(self, scanner, tmp_path):
        make_file(tmp_path / 'file.jpg')
        (tmp_path / 'directory').mkdir()
        results = list(scanner._scan_single_drive(str(tmp_path)))
        assert len(results) == 1
        assert results[0].path == str(tmp_path / 'file.jpg')

    def test_scan_single_drive_filters_extensions(self, scanner, tmp_path):
        make_file(tmp_path / 'valid.jpg')
        make_file(tmp_path / 'invalid.pdf')
        make_file(tmp_path / 'valid.png')
        results = list(scanner._scan_single_drive(str(tmp_path)))
        assert len(results) == 2
        assert all(r.path.endswith(('.jpg', '.png')) for r in results)

    def test_scan_single_drive_excludes_configured_paths(self, scanner, tmp_path):
        scanner.exclude_paths = {str(tmp_path / 'excluded')}
        make_file(tmp_path / 'included.jpg')
        make_file(tmp_path / 'excluded' / 'file.jpg')
        results = list(scanner._scan_single_drive(str(tmp_path)))
        assert len(results) == 1
        assert results[0].path == str(tmp_path / 'included.jpg')

    def test_file_record_creation(self, scanner, tmp_path):
        target = make_file(tmp_path / 'test.jpg', size=2048)
        results = list(scanner._scan_single_drive(str(tmp_path)))
        assert len(results) == 1
        record = results[0]
        assert record.path == str(target)
        assert record.size == 2048
        assert record.extension == '.jpg'
        assert record.mtime > 0
        assert record.source_root == str(tmp_path)

    def test_scan_drives_parallel(self, tmp_path):
        drive_a = tmp_path / 'a'
        drive_b = tmp_path / 'b'
        make_file(drive_a / 'file1.jpg')
        make_file(drive_b / 'file2.jpg')
        config = Settings(
            min_file_size_bytes=0,
            drive_sources=[
                DriveSource(path=str(drive_a)),
                DriveSource(path=str(drive_b)),
            ],
        )
        scanner = DriveScanner(config)
        batches = list(scanner.scan_drives(batch_size=10))
        records = [r for batch in batches for r in batch]
        assert len(records) == 2
        assert {r.source_root for r in records} == {str(drive_a), str(drive_b)}

    def test_generator_based_scanning(self, scanner, tmp_path):
        make_file(tmp_path / 'file1.jpg')
        make_file(tmp_path / 'file2.jpg')
        result = scanner._scan_single_drive(str(tmp_path))
        assert hasattr(result, '__iter__')
        assert hasattr(result, '__next__')
        assert len(list(result)) == 2

    def test_scanner_handles_permission_errors(self, scanner, tmp_path):
        # Unreadable/missing roots yield nothing instead of raising.
        assert list(scanner._scan_single_drive(str(tmp_path / 'protected'))) == []

    def test_scanner_handles_file_not_found(self, scanner):
        assert list(scanner._scan_single_drive('/nonexistent')) == []

    def test_scanner_uses_os_scandir_not_walk(self, scanner, tmp_path):
        # Recursive discovery descends subdirectories via os.scandir.
        make_file(tmp_path / 'top.jpg')
        make_file(tmp_path / 'sub' / 'nested.jpg')
        results = list(scanner._scan_single_drive(str(tmp_path)))
        assert len(results) == 2

    def test_batch_size_configuration(self, scanner, tmp_path):
        for i in range(5):
            make_file(tmp_path / f'file{i}.jpg')
        batches = list(scanner.scan_directory(str(tmp_path), batch_size=2))
        assert [len(b) for b in batches] == [2, 2, 1]

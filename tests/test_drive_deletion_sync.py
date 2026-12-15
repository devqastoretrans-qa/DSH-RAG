"""
Unit tests for DriveMonitor deleted-file vector cleanup (B4 / MEM-03).
Uses mocked Google Drive and Qdrant services so no live API or disk lock is touched.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.drive_monitor import DriveMonitor


def _make_point(fid):
    return SimpleNamespace(payload={"drive_file_id": fid})


def test_drive_monitor_purges_deleted_drive_files_and_keeps_local():
    mock_drive = MagicMock()
    mock_drive.is_configured.return_value = True
    # Only 'drv_keep' remains in Drive; 'drv_deleted' was removed
    mock_drive.list_pdf_files.return_value = [
        {"id": "drv_keep", "name": "keep.pdf", "modifiedTime": "2026-12-15T00:00:00Z"}
    ]

    mock_tracker = MagicMock()
    mock_tracker.should_process_drive_file.return_value = (False, "UNCHANGED", "doc_keep")

    mock_qdrant = MagicMock()
    # Simulate 'documents' having drv_keep, drv_deleted, and a manual 'local' upload
    def fake_scroll(collection_name, **kwargs):
        if collection_name == "documents":
            return ([_make_point("drv_keep"), _make_point("drv_deleted"), _make_point("local")], None)
        return ([], None)

    mock_qdrant.client.scroll.side_effect = fake_scroll

    monitor = DriveMonitor()
    monitor.drive_service = mock_drive
    monitor.tracker = mock_tracker
    with patch("src.qdrant_service.get_qdrant_service", return_value=mock_qdrant):
        res = monitor.scan_and_process()

    assert res["deleted"] == 1
    mock_qdrant.delete_drive_file_vectors.assert_called_once_with("drv_deleted", collection_name="documents")


def test_drive_monitor_aborts_deletion_on_drive_api_error():
    mock_drive = MagicMock()
    mock_drive.is_configured.return_value = True
    mock_drive.list_pdf_files.side_effect = RuntimeError("Google Drive API timeout")

    mock_qdrant = MagicMock()
    monitor = DriveMonitor()
    monitor.drive_service = mock_drive
    monitor.tracker = MagicMock()

    with patch("src.qdrant_service.get_qdrant_service", return_value=mock_qdrant):
        res = monitor.scan_and_process()

    assert "Google Drive API timeout" in (res.get("error") or "")
    mock_qdrant.delete_drive_file_vectors.assert_not_called()

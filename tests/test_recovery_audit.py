"""Bounded recovery regressions, isolated profiles and no neural inference.

Reuse the existing desktop harness instead of repeating its UI/audio stubs.
Saved-export stand-ins are explicitly copied procedural clips; these tests
claim queue/state safety, not neural quality or actual scale completion.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import time

import pytest
from PySide6.QtTest import QTest

from magic_upscale import app as desktop
from test_desktop import isolated, make_vfr, qapp, stub_worker, attest_ui_artifact, settle_sources


@pytest.fixture
def small_source(isolated):
    source = isolated.root / "procedural-source.mp4"
    make_vfr(source)
    return source


def queue_path(isolated):
    path = isolated.root / "state/queue.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def valid_row(source):
    return {"id": "retained-valid-row", "name": source.name, "source": str(source), "status": "ready",
            "info": desktop.probe(source), "scale": 2, "preset": "Preserve Detail", "provider": "cpu", "model": "nomos", "error": ""}


def test_crash_during_completed_file_preview_preserves_completed_export(isolated, small_source, stub_worker):
    window = isolated.create()
    window.import_files([str(small_source)])
    output, old_preview = isolated.root / "existing-export.mp4", isolated.root / "existing-preview.mp4"
    shutil.copyfile(small_source, output)
    shutil.copyfile(small_source, old_preview)
    before = hashlib.sha256(output.read_bytes()).hexdigest()
    window.jobs[0].update(status="complete")
    attest_ui_artifact(window.jobs[0], output, "output")
    attest_ui_artifact(window.jobs[0], old_preview, "preview")
    window.select_job(0)
    window.preview_button.click()
    persisted = json.loads(queue_path(isolated).read_text())
    assert persisted[0]["status"] == "previewing"
    assert persisted[0]["_preview_return_status"] == "complete"
    # Reopen the persisted crash boundary without completing the controlled
    # preview worker. The already completed artifact must remain complete.
    reopened = isolated.create()
    job = reopened.jobs[0]
    assert job["status"] == "complete"
    assert job["output"] == str(output)
    assert "_preview_return_status" not in job
    assert "preview" in job["error"].lower() and "preserv" in job["error"].lower()
    reopened.list.setCurrentRow(0)
    settle_sources(reopened, isolated.app)
    assert Path(reopened.compare.result.container.name) == output
    assert hashlib.sha256(output.read_bytes()).hexdigest() == before


def test_mixed_valid_and_corrupt_rows_keep_valid_jobs_and_exact_original(isolated, small_source):
    path = queue_path(isolated)
    original = json.dumps([valid_row(small_source), {"status": "ready"}], indent=1).encode()
    path.write_bytes(original)
    window = isolated.create()
    assert len(window.jobs) == 1
    assert window.jobs[0]["id"] == "retained-valid-row"
    assert window.jobs[0]["source"] == str(small_source)
    backups = list(window.data.glob("queue-invalid-*.json"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    assert json.loads(path.read_text())[0]["id"] == "retained-valid-row"
    assert "preserved" in window.status.text().lower()


@pytest.mark.parametrize("payload", [None, {"jobs": []}, "not a queue", [None],
    [{"id": "bad", "name": "bad.mp4", "source": "/unused-local-path.mp4", "status": None}],
    [{"id": "bad", "name": "bad.mp4", "source": "/unused-local-path.mp4", "status": "ready", "info": {"duration": "wrong type"}}],
    [{"id": "bad", "name": "bad.mp4", "source": "/unused-local-path.mp4", "status": "ready", "scale": True}],
], ids=["null-document", "object-document", "string-document", "null-row", "typed-status", "typed-duration", "boolean-scale"])
def test_invalid_saved_queue_documents_start_safely_and_preserve_bytes(isolated, payload):
    path = queue_path(isolated)
    original = json.dumps(payload).encode()
    path.write_bytes(original)
    window = isolated.create()
    assert window.jobs == []
    assert json.loads(path.read_text()) == []
    backups = list(window.data.glob("queue-invalid-*.json"))
    assert len(backups) == 1 and backups[0].read_bytes() == original


def test_partly_written_queue_json_is_quarantined_without_startup_failure(isolated):
    path = queue_path(isolated)
    original = b'[{"id": "interrupted-storage-write", "status": '
    path.write_bytes(original)
    window = isolated.create()
    assert not window.jobs
    assert list(window.data.glob("queue-invalid-*.json"))[0].read_bytes() == original
    assert json.loads(path.read_text()) == []


def test_corrupt_queue_backup_denial_blocks_future_replacement(isolated, small_source, monkeypatch):
    path = queue_path(isolated)
    original = json.dumps([valid_row(small_source), None]).encode()
    path.write_bytes(original)
    real_rename = Path.rename

    def denied_backup(candidate, target):
        if candidate == path:
            raise PermissionError("Audit simulated backup permission denial")
        return real_rename(candidate, target)

    monkeypatch.setattr(Path, "rename", denied_backup)
    window = isolated.create()
    assert [job["id"] for job in window.jobs] == ["retained-valid-row"]
    assert path.read_bytes() == original
    assert not list(window.data.glob("queue-invalid-*.json"))
    window.jobs.clear()
    window.save_queue()
    assert path.read_bytes() == original
    assert "preserved" in window.status.text().lower()


def test_queue_save_denial_keeps_prior_bytes_and_reports_visible_error(isolated, small_source, monkeypatch):
    window = isolated.create()
    window.import_files([str(small_source)])
    path = queue_path(isolated)
    original = path.read_bytes()
    real_write = Path.write_text

    def denied_queue_temporary(candidate, *args, **kwargs):
        if candidate.parent == window.data and candidate.name.startswith(".queue-") and candidate.suffix == ".tmp":
            raise PermissionError("Audit simulated read-only profile")
        return real_write(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", denied_queue_temporary)
    window.jobs[0]["error"] = "New unsaved state"
    window.save_queue()
    assert path.read_bytes() == original
    assert "queue" in window.status.text().lower() and "read-only profile" in window.status.text()
    assert not list(window.data.glob(".queue-*.tmp"))


def test_legacy_failed_row_without_settings_can_be_retried(isolated, small_source, stub_worker):
    path = queue_path(isolated)
    path.write_text(json.dumps([{"id": "old-failed-row", "name": small_source.name, "source": str(small_source),
                                "status": "failed", "error": "Old import error"}]))
    window = isolated.create()
    window.list.setCurrentRow(0)
    window.retry_button.click()
    window.start_button.click()
    assert window.worker.job["scale"] == 2
    assert window.worker.job["preset"] == "Preserve Detail"
    assert window.worker.job["model"] == "nomos"
    assert window.worker.job["provider"] == "cpu"


class InferenceForbidden:
    calls = 0

    def enhance(self, *args, **kwargs):
        type(self).calls += 1
        raise AssertionError("Invalid source must fail before enhancement")

    def receipt(self):
        return {"audit_inference_forbidden": True}


def settle_real_worker(window, app):
    worker = window.worker
    if worker is None:
        app.processEvents()
        assert not window.batch_running
        return
    if not worker.wait(5000):
        worker.cancel_event.set()
        worker.wait(1000)
        pytest.fail("Failure-only worker did not finish within5seconds")
    deadline = time.monotonic() + 2
    while (window.worker is not None or window.batch_running) and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert window.worker is None and not window.batch_running
    assert window.start_button.isEnabled() and window.preview_button.isEnabled()
    assert all(control.isEnabled() for control in (window.preset, window.scale, window.model, window.provider))


@pytest.mark.parametrize("change", ["deleted", "corrupted"])
def test_actual_worker_rejects_source_changed_after_queue_without_output(isolated, small_source, monkeypatch, change):
    window = isolated.create()
    window.import_files([str(small_source)])
    if change == "deleted":
        small_source.unlink()
        remaining = None
    else:
        small_source.write_bytes(b"Locally generated invalid-media test bytes")
        remaining = small_source.read_bytes()
    InferenceForbidden.calls = 0
    monkeypatch.setattr(desktop, "Model", lambda *_: InferenceForbidden())
    window.start_button.click()
    settle_real_worker(window, isolated.app)
    assert window.jobs[0]["status"] == "failed"
    assert window.jobs[0]["error"]
    assert InferenceForbidden.calls == 0
    assert not list(window.output_directory.glob("*.mp4"))
    assert not list(window.output_directory.glob("*.receipt.json"))
    assert not list(window.output_directory.glob(".*.partial-*"))
    assert (small_source.read_bytes() if small_source.exists() else None) == remaining


@pytest.mark.parametrize("damage", ["missing-pack", "checksum-corruption"])
@pytest.mark.parametrize("operation", ["preview", "batch"])
def test_actual_worker_rejects_model_damage_after_queue_before_processing(isolated, small_source, monkeypatch, damage, operation):
    window = isolated.create()
    window.import_files([str(small_source)])
    before = hashlib.sha256(small_source.read_bytes()).hexdigest()
    pack = isolated.root / "damaged-offline-pack"
    if damage == "checksum-corruption":
        pack.mkdir()
        expected = b"Original tiny placeholder, not an ONNX model"
        (pack / "model.onnx").write_bytes(b"X" * len(expected))
        (pack / "manifest.json").write_text(json.dumps({"id": "audit-pack", "name": "Audit pack rejected before graph loading", "scale": 2,
            "model_filename": "model.onnx", "artifacts": [{"filename": "model.onnx", "bytes": len(expected), "sha256": hashlib.sha256(expected).hexdigest()}]}))
    monkeypatch.setattr(desktop, "pack_path", lambda *_: pack)
    calls = []

    def forbidden_processing(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Damaged model must fail before video processing/inference")

    monkeypatch.setattr(desktop, "process_video", forbidden_processing)
    (window.preview_button if operation == "preview" else window.start_button).click()
    settle_real_worker(window, isolated.app)
    assert window.jobs[0]["status"] == "failed"
    assert "model" in window.jobs[0]["error"].lower()
    assert not calls
    assert not list(window.cache.glob("*.mp4"))
    assert not list(window.cache.glob("*.receipt.json"))
    assert not list(window.output_directory.glob("*.mp4"))
    assert hashlib.sha256(small_source.read_bytes()).hexdigest() == before
    assert window.compare.right.rgb is None
    assert not any(key.startswith("_preview_") for key in window.jobs[0])

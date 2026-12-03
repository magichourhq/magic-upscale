"""Desktop state, queue and comparison regressions without real inference.

Qt runs offscreen. Every queue/cache path is redirected to pytest's temporary
directory, and audio is a controllable stub. Public frozen clips are decoded
where they exist; their absence is an explicit skip, never invented evidence.
"""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import av
import numpy as np
import pytest
from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

from magic_upscale import app as desktop


FROZEN = Path(__file__).resolve().parents[2] / "fixtures" / "frozen"


class Event:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in self.callbacks[:]:
            callback(*args)


class AudioStub:
    def __init__(self, *_):
        self.muted = False

    def setVolume(self, value):
        self.volume = value

    def setMuted(self, value):
        self.muted = value


class PlayerStub:
    def __init__(self, *_):
        self.position_ms = 0
        self.is_playing = False

    def setAudioOutput(self, output):
        self.output = output

    def setSource(self, url):
        self.url = url

    def setPosition(self, milliseconds):
        self.position_ms = milliseconds

    def position(self):
        return self.position_ms

    def play(self):
        self.is_playing = True

    def pause(self):
        self.is_playing = False



def attest_ui_artifact(job, path, kind):
    """Explicitly attested UI-only stand-in; not neural export correctness."""
    identity = desktop.source_identity(job["source"])
    assert job.get("source_identity", identity) == identity
    source_hash = hashlib.sha256(Path(job["source"]).read_bytes()).hexdigest()
    result_hash = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    receipt = {"ui_state_control_only": True, "source": job["source"], "destination": str(path),
               "source_sha256": source_hash, "output_sha256": result_hash,
               "preview_seconds": 2.0 if kind == "preview" else None,
               "validation": {"decoded": True, "timing_preserved": True, "audio_bitstream_preserved": True}}
    Path(str(path) + ".receipt.json").write_text(json.dumps(receipt))
    metadata = desktop.artifact_metadata(path, receipt, threading.Event())
    job.update(source_sha256=source_hash, source_identity=identity)
    job[kind], job[kind + "_meta"] = str(path), metadata
    return metadata


def settle_sources(window, app):
    deadline = time.monotonic() + 5
    while (window.source_verifier or window._pending_source_verification) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    app.processEvents()
    assert window.source_verifier is None and not window._pending_source_verification


class ControlledWorker:
    """UI-only worker: the test chooses when progress and completion arrive."""
    instances = []

    def __init__(self, job, destination, preview=False):
        self.job = dict(job)
        self.destination = Path(destination)
        self.preview = preview
        self.cancel_event = threading.Event()
        self.progress, self.finished_job, self.finished = Event(), Event(), Event()
        self.running = False
        type(self).instances.append(self)

    def start(self):
        self.running = True

    def isRunning(self):
        return self.running

    def deleteLater(self):
        pass

    def finish(self, status="complete", path=None, error=""):
        self.running = False
        result = {"status": status, "error": error}
        if status == "complete":
            target = self.destination
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path or self.job["source"], target)
            control = dict(self.job)
            kind = "preview" if self.preview else "output"
            metadata = attest_ui_artifact(control, target, kind)
            result.update(path=str(target), seconds=0.1, source_identity=control["source_identity"],
                          source_sha256=control["source_sha256"], artifact_meta=metadata)
        self.finished_job.emit(result)
        self.finished.emit()


@pytest.fixture(scope="session")
def qapp():
    was_test_mode = QStandardPaths.isTestModeEnabled()
    QStandardPaths.setTestModeEnabled(True)
    app = QApplication.instance() or QApplication([])
    old_name, old_org = app.applicationName(), app.organizationName()
    app.setApplicationName("MagicUpscaleDesktopTests")
    app.setOrganizationName("MagicUpscaleTests")
    yield app
    app.setApplicationName(old_name)
    app.setOrganizationName(old_org)
    QStandardPaths.setTestModeEnabled(was_test_mode)


@pytest.fixture
def isolated(qapp, tmp_path, monkeypatch):
    directories = {
        QStandardPaths.StandardLocation.AppLocalDataLocation: tmp_path / "state",
        QStandardPaths.StandardLocation.CacheLocation: tmp_path / "cache",
    }
    original_location = desktop.QStandardPaths.writableLocation
    monkeypatch.setattr(
        desktop.QStandardPaths, "writableLocation",
        staticmethod(lambda location: str(directories[location]) if location in directories else original_location(location)),
    )
    monkeypatch.setattr(desktop, "QAudioOutput", AudioStub)
    monkeypatch.setattr(desktop, "QMediaPlayer", PlayerStub)
    ControlledWorker.instances = []
    windows = []

    def make_window():
        window = desktop.MainWindow()
        window.output_directory = tmp_path / "exports"
        assert window.data == directories[QStandardPaths.StandardLocation.AppLocalDataLocation]
        assert window.cache.is_relative_to(tmp_path)
        windows.append(window)
        return window

    yield SimpleNamespace(create=make_window, root=tmp_path, app=qapp)
    for window in windows:
        window.batch_running = False
        if window.worker is not None:
            window.worker.cancel_event.set()
            window.worker.running = False
            window.worker = None
        window.close()
        window.deleteLater()
    qapp.processEvents()


@pytest.fixture
def clips():
    paths = [FROZEN / name for name in ("compressed-phone.mp4", "cgi-face.mp4", "synthetic-product-text.mp4")]
    if not all(path.is_file() for path in paths):
        pytest.skip("Public frozen fixture pack is not present beside this checkout")
    return paths


@pytest.fixture
def stub_worker(monkeypatch):
    monkeypatch.setattr(desktop, "Worker", ControlledWorker)
    return ControlledWorker


def stored(window):
    return json.loads((window.data / "queue.json").read_text())


def test_import_real_fixtures_decodes_and_does_not_modify_them(isolated, clips):
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in clips}
    window = isolated.create()
    window.import_files([str(path) for path in clips])
    assert len(window.jobs) == 3
    assert all(j["status"] == "ready" for j in window.jobs), [(j["name"], j["error"]) for j in window.jobs]
    assert [(j["info"]["width"], j["info"]["height"]) for j in window.jobs] == [(216, 384), (256, 144), (384, 216)]
    assert all(j["status"] == "ready" and len(j["info"]["audio"]) == 1 for j in window.jobs)
    assert window.selected()["source"] == str(clips[0])
    assert window.compare.left.rgb.shape == (384, 216, 3)
    assert len(stored(window)) == 3
    assert before == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in clips}


def test_invalid_import_has_actionable_per_file_failure(isolated):
    bad = isolated.root / "not-a-video.mp4"
    bad.write_bytes(b"An invalid local test file, not customer media.")
    window = isolated.create()
    window.import_files([str(bad)])
    assert len(window.jobs) == 1
    assert window.jobs[0]["status"] == "failed"
    assert window.jobs[0]["error"]
    assert "Failed" in window.list.item(0).text()
    assert stored(window)[0]["error"] == window.jobs[0]["error"]


def test_per_file_settings_survive_selection_and_batch_start(isolated, clips, stub_worker):
    window = isolated.create()
    window.import_files([str(path) for path in clips[:2]])
    window.preset.setCurrentText("Clean Compression")
    window.scale.setCurrentIndex(1)
    chosen = dict(window.current_settings())
    window.list.setCurrentRow(1)
    assert window.current_settings()["scale"] == 2
    assert window.current_settings()["preset"] == "Preserve Detail"
    window.list.setCurrentRow(0)
    assert window.current_settings() == chosen
    assert "Clean Compression" in window.preset_note.text()
    window.start_button.click()
    assert window.jobs[0]["status"] == "processing"
    assert window.jobs[1]["status"] == "queued"
    assert stub_worker.instances[0].job["scale"] == 4
    assert stub_worker.instances[0].job["preset"] == "Clean Compression"
    assert window.jobs[1]["scale"] == 2
    assert window.jobs[1]["preset"] == "Preserve Detail"
    assert stub_worker.instances[0].destination != clips[0]
    assert stub_worker.instances[0].destination.is_relative_to(isolated.root)


def test_cancel_pending_and_retry_persist_without_running_it(isolated, clips, stub_worker):
    window = isolated.create()
    window.import_files([str(path) for path in clips[:2]])
    window.start_button.click()
    active = window.worker
    window.list.setCurrentRow(1)
    window.cancel_button.click()
    assert window.jobs[1]["status"] == "cancelled"
    assert stored(window)[1]["status"] == "cancelled"
    assert window.status.text().startswith("Cancelled:")
    assert clips[1].name in window.status.text()
    assert "active export continues" in window.status.text()
    assert len(stub_worker.instances) == 1
    assert not active.cancel_event.is_set()
    window.jobs[1]["error"] = "Old attempt"
    window.retry_button.click()
    assert window.jobs[1]["status"] == "ready"
    assert stored(window)[1]["status"] == "ready"
    assert window.jobs[1]["error"] == ""
    assert len(stub_worker.instances) == 1
    window.list.setCurrentRow(0)
    window.cancel_button.click()
    assert active.cancel_event.is_set()


def test_batch_continues_after_failure_and_preserves_per_file_results(isolated, clips, stub_worker):
    window = isolated.create()
    window.import_files([str(path) for path in clips[:2]])
    window.start_button.click()
    first = window.worker
    first.finish("failed", error="Model checksum failed. Recopy the offline pack.")
    isolated.app.processEvents()
    assert window.jobs[0]["status"] == "failed"
    assert "checksum" in window.jobs[0]["error"]
    assert window.jobs[1]["status"] == "processing"
    assert window.active_id == window.jobs[1]["id"]
    assert len(stub_worker.instances) == 2
    # An existing public clip stands in for a completed worker artifact. No
    # inference or export correctness is claimed by this UI-state test.
    window.worker.finish(path=clips[1])
    isolated.app.processEvents()
    assert [j["status"] for j in window.jobs] == ["failed", "complete"]
    assert window.jobs[1]["output"] == str(stub_worker.instances[1].destination)
    assert not window.batch_running
    assert window.worker is None
    assert window.start_button.isEnabled() and window.preview_button.isEnabled()
    window.list.setCurrentRow(0)
    window.retry_button.click()
    window.start_button.click()
    assert window.jobs[0]["status"] == "processing"
    assert len(stub_worker.instances) == 3
    assert window.worker.destination != first.destination
    assert window.worker.destination != clips[0]


def test_queue_reopen_marks_unfinished_attempts_interrupted(isolated, clips):
    window = isolated.create()
    window.import_files([str(clips[0])])
    template = window.jobs[0]
    output = isolated.root / "completed-export.mp4"
    shutil.copyfile(clips[0], output)
    states = ["processing", "previewing", "queued", "complete", "failed", "cancelled"]
    window.jobs = [{**template, "id": str(index), "status": status, "output": str(output) if status == "complete" else "", "error": "kept failure" if status == "failed" else ""} for index, status in enumerate(states)]
    window.refresh()
    reopened = isolated.create()
    assert [j["status"] for j in reopened.jobs] == ["interrupted", "interrupted", "interrupted", "complete", "failed", "cancelled"]
    assert all("Retry" in j["error"] for j in reopened.jobs[:3])
    assert reopened.jobs[4]["error"] == "kept failure"
    assert stored(reopened) == reopened.jobs


def test_complete_selection_uses_full_export_instead_of_old_preview(isolated, clips, monkeypatch):
    window = isolated.create()
    window.import_files([str(clips[0])])
    preview, output = isolated.root / "old-preview.mp4", isolated.root / "full-export.mp4"
    shutil.copyfile(clips[0], preview)
    shutil.copyfile(clips[0], output)
    window.jobs[0].update(status="complete")
    attest_ui_artifact(window.jobs[0], preview, "preview")
    attest_ui_artifact(window.jobs[0], output, "output")
    loads = []
    monkeypatch.setattr(window.compare, "load", lambda *args: loads.append(args))
    window.select_job(0)
    settle_sources(window, isolated.app)
    assert loads == [(str(clips[0]),), (str(clips[0]), str(output))]
    assert "Review the verified export" in window.status.text()
    assert "Preview" not in window.status.text()


def test_reopened_missing_export_has_actionable_failed_state(isolated, clips):
    window = isolated.create()
    window.import_files([str(clips[0])])
    window.jobs[0].update(status="complete", output=str(isolated.root / "deleted-export.mp4"))
    window.refresh()
    reopened = isolated.create()
    assert reopened.jobs[0]["status"] == "failed"
    assert "saved export" in reopened.jobs[0]["error"]
    assert "Retry" in reopened.jobs[0]["error"]
    assert stored(reopened)[0]["status"] == "failed"


def test_missing_cached_preview_falls_back_to_source(isolated, clips, monkeypatch):
    window = isolated.create()
    window.import_files([str(clips[0])])
    window.jobs[0]["preview"] = str(isolated.root / "removed-preview.mp4")
    loads = []
    monkeypatch.setattr(window.compare, "load", lambda *args: loads.append(args))
    window.select_job(0)
    assert loads == [(str(clips[0]),)]


def test_unknown_duration_does_not_break_selection(isolated, clips, monkeypatch):
    window = isolated.create()
    window.import_files([str(clips[0])])
    window.jobs[0]["info"]["duration"] = None
    monkeypatch.setattr(window.compare, "load", lambda *_: None)
    window.select_job(0)
    assert "duration unknown" in window.file_info.text().lower()


def test_changed_settings_remove_the_displayed_old_preview(isolated, clips):
    window = isolated.create()
    window.import_files([str(clips[1])])
    preview = isolated.root / "preview-control.mp4"
    shutil.copyfile(clips[1], preview)
    attest_ui_artifact(window.jobs[0], preview, "preview")
    window.select_job(0)
    settle_sources(window, isolated.app)
    assert window.compare.result is not None
    assert window.compare.right.rgb is not None
    window.scale.setCurrentIndex(1)
    assert window.jobs[0]["scale"] == 4
    assert "preview" not in window.jobs[0]
    assert window.compare.result is None
    assert window.compare.right.rgb is None


def test_removing_finished_updates_the_selected_video_and_empty_state(isolated, clips):
    window = isolated.create()
    window.import_files([str(clips[1]), str(clips[0])])
    output = isolated.root / "complete-control.mp4"
    shutil.copyfile(clips[1], output)
    window.jobs[0].update(status="complete")
    attest_ui_artifact(window.jobs[0], output, "output")
    window.select_job(0)
    settle_sources(window, isolated.app)
    window.remove_finished()
    assert window.selected()["source"] == str(clips[0])
    assert window.file_title.text() == clips[0].name
    assert window.compare.original_path == clips[0]
    assert window.compare.left.rgb.shape == (384, 216, 3)
    window.progress.setValue(1000)
    window.jobs[0]["status"] = "cancelled"
    window.remove_finished()
    assert not window.jobs
    assert window.compare.original is None
    assert window.compare.left.rgb is None and window.compare.right.rgb is None
    assert "Import" in window.compare.left.text()
    assert window.compare.limit == window.compare.position == 0
    assert window.compare.slider.maximum() == 0
    assert window.compare.time_label.text() == "0.00s / 0.00s"
    assert window.progress.value() == 0


@pytest.mark.parametrize("outcome", ["complete", "cancelled", "failed"])
def test_preview_of_completed_file_preserves_its_export_state(isolated, clips, stub_worker, outcome):
    window = isolated.create()
    window.import_files([str(clips[1])])
    job = window.jobs[0]
    output = isolated.root / "previous-complete-control.mp4"
    shutil.copyfile(clips[1], output)
    job.update(status="complete")
    attest_ui_artifact(job, output, "output")
    window.select_job(0)
    settle_sources(window, isolated.app)
    window.preview_button.click()
    assert all(not control.isEnabled() for control in (window.preset, window.scale, window.model, window.provider))
    window.worker.finish(status=outcome, path=clips[1], error="Preview attempt control")
    isolated.app.processEvents()
    assert job["status"] == "complete"
    assert job["output"] == str(output)
    assert "_preview_return_status" not in job
    assert all(control.isEnabled() for control in (window.preset, window.scale, window.model, window.provider))
    previous_workers = len(stub_worker.instances)
    window.start_button.click()
    assert len(stub_worker.instances) == previous_workers


def test_single_clock_samples_both_readers_at_the_same_instant(isolated, monkeypatch):
    comparison = desktop.Comparison()
    calls = [[], []]
    pixels = np.zeros((32, 48, 3), dtype=np.uint8)
    comparison.original = SimpleNamespace(frame_at=lambda seconds: calls[0].append(seconds) or pixels, close=lambda: None)
    comparison.result = SimpleNamespace(frame_at=lambda seconds: calls[1].append(seconds) or pixels, close=lambda: None)
    comparison.limit = 2.0
    comparison.anchor = 100.0
    comparison.playing = True
    monkeypatch.setattr(desktop.time, "monotonic", lambda: 100.417)
    comparison.tick()
    assert calls[0] == calls[1]
    assert calls[0][0] == pytest.approx(0.417)
    assert comparison.player.position() == 417
    monkeypatch.setattr(desktop.time, "monotonic", lambda: 103.0)
    comparison.tick()
    assert calls[0][-1] == calls[1][-1] == 2.0
    assert not comparison.playing
    comparison.close_readers()
    comparison.deleteLater()


def test_pixel_inspection_compares_matching_region_at_output_pixel_size(isolated, monkeypatch):
    comparison = desktop.Comparison()
    y, x = np.indices((96, 160))
    source = np.stack([x, y, (x + y) % 256], axis=2).astype(np.uint8)
    result = np.repeat(np.repeat(source, 2, axis=0), 2, axis=1)
    comparison.left.set_frame(source)
    comparison.right.set_frame(result)
    comparison.set_crop(.99, .01)
    captured = []
    real_pixmap = desktop.pixmap
    monkeypatch.setattr(desktop, "pixmap", lambda rgb: captured.append(np.array(rgb)) or real_pixmap(rgb))
    monkeypatch.setattr(desktop.QDialog, "exec", lambda _dialog: 0)
    comparison.crop_dialog()
    expected = result[:128, 192:320]
    assert len(captured) == 2
    assert captured[0].shape == captured[1].shape == (128, 128, 3)
    assert np.array_equal(captured[0], expected)
    assert np.array_equal(captured[1], expected)
    comparison.deleteLater()


def test_anamorphic_preview_and_crop_click_use_display_aspect_ratio(isolated):
    from PySide6.QtCore import QPointF
    panel = desktop.ImagePanel("Test")
    panel.resize(600, 300)
    pixels = np.zeros((32, 48, 3), dtype=np.uint8)
    panel.set_frame(pixels, 2.)
    assert (panel.pixmap().width(), panel.pixmap().height()) == (600, 200)
    assert panel.rgb.shape == (32, 48, 3)  # Pixel inspection retains native raster.
    clicks = []
    panel.clicked.connect(lambda x, y: clicks.append((x, y)))
    panel.mousePressEvent(SimpleNamespace(position=lambda: QPointF(450, 100)))
    assert clicks == [pytest.approx((.75, .25))]
    panel.deleteLater()


def make_vfr(path):
    with av.open(str(path), "w") as output:
        video = output.add_stream("libx264", rate=25)
        video.width, video.height, video.pix_fmt = 48, 32, "yuv420p"
        video.time_base = video.codec_context.time_base = Fraction(1, 1000)
        video.options = {"bf": "0", "preset": "ultrafast", "crf": "15"}
        for index, pts in enumerate([0, 40, 120, 160, 280, 320, 440, 480]):
            frame = av.VideoFrame.from_ndarray(np.full((32, 48, 3), index * 25, np.uint8), format="rgb24")
            frame.pts, frame.time_base = pts, Fraction(1, 1000)
            for packet in video.encode(frame):
                output.mux(packet)
        for packet in video.encode(None):
            output.mux(packet)


def test_next_frame_visits_vfr_presentation_frames_without_repeating(isolated):
    source = isolated.root / "variable-timing.mp4"
    make_vfr(source)
    comparison = desktop.Comparison()
    try:
        comparison.load(source)
        actual = []
        for _ in range(7):
            comparison.step_button.click()
            actual.append(comparison.position)
        assert actual == pytest.approx([.04, .12, .16, .28, .32, .44, .48], abs=0.00001)
    finally:
        comparison.close_readers()
        comparison.deleteLater()


@pytest.mark.parametrize("outcome", ["complete", "failed", "cancelled"])
def test_worker_terminal_states_and_receipt_only_on_success(isolated, clips, monkeypatch, outcome):
    destination = isolated.root / "worker-output.mp4"
    job = {"source": str(clips[1]), "source_identity": desktop.source_identity(clips[1]), "scale": 2, "preset": "Preserve Detail", "provider": "cpu", "model": "nomos"}
    worker = desktop.Worker(job, destination, preview=True)
    received, progress, calls = [], [], []
    worker.finished_job.connect(received.append)
    worker.progress.connect(progress.append)
    model = SimpleNamespace(receipt=lambda: {"test_stub": True})
    monkeypatch.setattr(desktop, "Model", lambda *_: model)
    monkeypatch.setattr(desktop, "pack_path", lambda *_: isolated.root / "stub-pack")

    def fake_process(source, output, settings, selected_model, cancel, callback, preview_seconds):
        calls.append((source, output, settings, selected_model, preview_seconds))
        callback({"phase": "Testing worker state", "fraction": None})
        if outcome == "cancelled":
            cancel.set()
            raise InterruptedError("Canceled between test tiles")
        if outcome == "failed":
            raise RuntimeError("Model checksum mismatch")
        output.write_bytes(b"Stub artifact; no real video processing claimed")
        return {"ui_state_test_stub": True, "source": str(source), "destination": str(output),
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "preview_seconds": preview_seconds,
                "validation": {"decoded": True, "timing_preserved": True, "audio_bitstream_preserved": True}}

    monkeypatch.setattr(desktop, "process_video", fake_process)
    # The worker must use the launch-time snapshot, even if UI state changes.
    job["scale"] = 4
    worker.run()
    assert len(received) == 1
    assert received[0]["status"] == outcome
    assert calls[0][2].scale == 2
    assert calls[0][4] == 2.0
    assert calls[0][3] is model
    receipt = Path(str(destination) + ".receipt.json")
    assert receipt.exists() == (outcome == "complete")
    if outcome == "complete":
        assert json.loads(receipt.read_text())["model"] == {"test_stub": True}
        assert received[0]["path"] == str(destination)
    else:
        assert received[0]["error"]
        assert not destination.exists()
    assert [p["phase"] for p in progress[:2]] == ["Checking source identity", "Verifying offline model pack"]
    worker.deleteLater()

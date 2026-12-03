"""Source/result association and verifier lifecycle controls for the isolated patch.

All media is tiny, generated locally. Attested copies are explicit UI controls,
not neural-quality or media-validation evidence.
"""
from __future__ import annotations

import copy
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace

import av
import numpy as np
import pytest

from magic_upscale import app as desktop
from test_desktop import (qapp, isolated, stub_worker, ControlledWorker,
                          attest_ui_artifact, settle_sources)


def make_clip(path, color=(180, 20, 20), width=48, height=32):
    with av.open(str(path), "w") as output:
        stream = output.add_stream("libx264", rate=4)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.codec_context.thread_count = 1
        stream.options = {"bf": "0", "preset": "ultrafast", "crf": "15"}
        for index in range(4):
            rgb = np.empty((height, width, 3), dtype=np.uint8)
            rgb[:] = color
            rgb[4:12, 4 + index * 2:12 + index * 2] = (230, 230, 230)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = index, Fraction(1, 4)
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)


def saved_pair(isolated, kind="preview"):
    source = isolated.root / "source.mp4"
    make_clip(source)
    window = isolated.create()
    window.import_files([str(source)])
    job = window.jobs[0]
    result = isolated.root / (kind + ".mp4")
    shutil.copyfile(source, result)
    attest_ui_artifact(job, result, kind)
    job["status"] = "complete" if kind == "output" else "ready"
    window.refresh()
    window.select_job(0)
    settle_sources(window, isolated.app)
    assert window.compare.result is not None
    return window, job, source, result


def replace_source(source, width=64):
    temporary = source.with_name("new-source.mp4")
    make_clip(temporary, (20, 20, 180), width, 40)
    temporary.replace(source)


def pump_until(app, predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.002)
    app.processEvents()
    assert predicate()


@pytest.mark.parametrize("kind", ["preview", "output"])
@pytest.mark.parametrize("reopen", [False, True])
def test_replaced_source_never_pairs_old_artifact(isolated, kind, reopen):
    window, job, source, result = saved_pair(isolated, kind)
    retained = {path: path.read_bytes() for path in (result, Path(str(result) + ".receipt.json"))}
    replace_source(source)
    if reopen:
        window.save_queue()
        window.close()
        window = isolated.create()
        window.list.setCurrentRow(0)
        window.select_job(0)
        job = window.jobs[0]
    else:
        window.select_job(0)
    settle_sources(window, isolated.app)
    assert job["status"] == "failed" and job["source_changed"]
    assert window.compare.original is None and window.compare.result is None
    assert window.compare.right.rgb is None and "Retry" in window.status.text()
    assert all(path.read_bytes() == content for path, content in retained.items())


@pytest.mark.parametrize("kind", ["preview", "output"])
def test_live_replacement_clears_selected_pair_without_reselection(isolated, kind):
    window, job, source, result = saved_pair(isolated, kind)
    replace_source(source)
    pump_until(isolated.app, lambda: bool(job.get("source_changed")))
    assert window.compare.original is None and window.compare.result is None
    assert window.compare.left.rgb is None and window.compare.right.rgb is None
    assert result.is_file()


@pytest.mark.parametrize("mutate", ["result", "receipt"])
def test_live_result_or_receipt_replacement_clears_only_comparison(isolated, mutate):
    window, job, source, result = saved_pair(isolated, "output")
    original_source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    path = result if mutate == "result" else Path(str(result) + ".receipt.json")
    changed = path.read_bytes() + b"\nexternal mutation"
    path.write_bytes(changed)
    window.watch_selected_source()
    assert job["status"] == "failed" and not job.get("source_changed")
    assert window.compare.result is None and window.compare.right.rgb is None
    assert path.read_bytes() == changed
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_source_hash


def test_retry_adopts_changed_source_and_reprobes_but_preserves_exports(isolated):
    window, job, source, result = saved_pair(isolated, "output")
    old_identity = copy.deepcopy(job["source_identity"])
    retained = {p: p.read_bytes() for p in (result, Path(str(result) + ".receipt.json"))}
    replace_source(source, width=64)
    window.watch_selected_source()
    window.retry_button.click()
    assert job["status"] == "ready" and not job.get("source_changed")
    assert job["source_identity"] != old_identity
    assert (job["info"]["width"], job["info"]["height"]) == (64, 40)
    assert "source_sha256" not in job and "preview" not in job
    assert window.compare.original is not None and window.compare.result is None
    assert job["output"] == str(result)
    assert all(p.read_bytes() == content for p, content in retained.items())


def test_unknown_legacy_cached_export_fails_closed_and_retry_adopts(isolated):
    window, job, source, result = saved_pair(isolated, "output")
    for key in ("source_identity", "source_sha256", "output_meta"):
        job.pop(key)
    window.save_queue()
    window.close()
    window = isolated.create()
    window.list.setCurrentRow(0)
    job = window.jobs[0]
    assert job["source_changed"] and job["status"] == "failed"
    assert window.compare.original is None and window.compare.result is None
    assert result.is_file() and Path(str(result) + ".receipt.json").is_file()
    window.retry_button.click()
    assert job["status"] == "ready" and desktop._valid_identity(job["source_identity"])
    assert window.compare.original is not None and window.compare.result is None


def test_pending_queued_source_change_prevents_worker_start(isolated, stub_worker):
    first, second = isolated.root / "first.mp4", isolated.root / "second.mp4"
    make_clip(first)
    make_clip(second)
    window = isolated.create()
    window.import_files([str(first), str(second)])
    window.start_button.click()
    assert len(stub_worker.instances) == 1 and window.jobs[1]["status"] == "queued"
    replace_source(second)
    stub_worker.instances[0].finish()
    pump_until(isolated.app, lambda: not window.batch_running)
    assert len(stub_worker.instances) == 1
    assert window.jobs[1]["status"] == "failed" and window.jobs[1]["source_changed"]
    assert Path(window.jobs[0]["output"]).is_file()


@pytest.mark.parametrize("action", ["preview", "batch"])
def test_changed_source_rejected_before_worker_launch(isolated, stub_worker, action):
    source = isolated.root / "source.mp4"
    make_clip(source)
    window = isolated.create()
    window.import_files([str(source)])
    replace_source(source)
    (window.preview_button if action == "preview" else window.start_button).click()
    assert not stub_worker.instances
    assert window.jobs[0]["source_changed"] and window.compare.result is None


def test_cached_verification_hashes_off_gui_thread_then_reuses_unchanged_identity(isolated, monkeypatch):
    window, job, source, result = saved_pair(isolated, "output")
    real_verify = desktop.verify_comparison
    threads = []
    def tracked(*args):
        threads.append(threading.get_ident())
        return real_verify(*args)
    monkeypatch.setattr(desktop, "verify_comparison", tracked)
    window._verified_comparisons.clear()
    window.select_job(0)
    settle_sources(window, isolated.app)
    assert threads and all(value != threading.get_ident() for value in threads)
    window.select_job(0)
    settle_sources(window, isolated.app)
    assert len(threads) == 1 and window.compare.result is not None


@pytest.mark.parametrize("action", ["selection", "settings", "source", "remove", "remove_empty"])
def test_late_verifier_success_cannot_restore_invalidated_panes(isolated, monkeypatch, action):
    window, job, source, result = saved_pair(isolated, "output")
    second = isolated.root / "second.mp4"
    make_clip(second, (20, 180, 20))
    window.import_files([str(second)])
    if action == "remove_empty":
        window.jobs[1]["status"] = "cancelled"
    entered, release = threading.Event(), threading.Event()
    real_verify = desktop.verify_comparison
    def delayed(*args):
        key = real_verify(*args)
        entered.set()
        assert release.wait(3)
        return key  # Deliberately simulate a late success despite cancellation.
    monkeypatch.setattr(desktop, "verify_comparison", delayed)
    window._verified_comparisons.clear()
    window.list.setCurrentRow(0)
    pump_until(isolated.app, entered.is_set)
    try:
        if action == "selection":
            window.list.setCurrentRow(1)
        elif action == "settings":
            window.scale.setCurrentIndex(1)
        elif action == "source":
            replace_source(source)
            window.watch_selected_source()
        else:
            window.remove_finished()
            assert len(window.jobs) == (0 if action == "remove_empty" else 1)
    finally:
        release.set()
    settle_sources(window, isolated.app)
    assert window.compare.result is None and window.compare.right.rgb is None
    assert window._displayed_artifact is None
    assert result.is_file()


def test_close_cancels_and_reaps_active_verifier(isolated, monkeypatch):
    window, job, source, result = saved_pair(isolated, "output")
    entered, stopped = threading.Event(), threading.Event()
    def cancellable(job, kind, cancel):
        entered.set()
        assert cancel.wait(3)
        stopped.set()
        raise InterruptedError("Expected close cancellation")
    monkeypatch.setattr(desktop, "verify_comparison", cancellable)
    window._verified_comparisons.clear()
    window.select_job(0)
    pump_until(isolated.app, entered.is_set)
    verifier = window.source_verifier
    window.close()
    assert stopped.is_set() and not verifier.isRunning()
    assert window.source_verifier is None and window._closing
    isolated.app.processEvents()  # A queued success/failure cannot reload a closed window.
    assert window.compare.original is None and window.compare.result is None


@pytest.mark.parametrize("target", ["source", "result"])
def test_fresh_verification_checks_hash_even_if_stat_identity_is_unreliable(isolated, monkeypatch, target):
    window, job, source, result = saved_pair(isolated, "output")
    path = source if target == "source" else result
    old = desktop.source_identity(path)
    path.write_bytes(path.read_bytes() + b"changed bytes with deliberately simulated stale stat")
    actual_identity = desktop._identity
    def simulated_stale_stat(value):
        if value.st_ino == old["inode"] and value.st_dev == old["device"]:
            return old
        return actual_identity(value)
    monkeypatch.setattr(desktop, "_identity", simulated_stale_stat)
    with pytest.raises(desktop.SourceChangedError if target == "source" else desktop.ResultChangedError):
        desktop.verify_comparison(job, "output", threading.Event())


def test_receipt_hash_alone_cannot_attest_wrong_source_association(isolated):
    window, job, source, result = saved_pair(isolated, "output")
    sidecar = Path(str(result) + ".receipt.json")
    receipt = json.loads(sidecar.read_text())
    receipt["source_sha256"] = "0" * 64
    sidecar.write_text(json.dumps(receipt))
    meta = job["output_meta"]
    meta["receipt_identity"] = desktop.source_identity(sidecar)
    meta["receipt_sha256"] = hashlib.sha256(sidecar.read_bytes()).hexdigest()
    with pytest.raises(desktop.ResultChangedError):
        desktop.verify_comparison(job, "output", threading.Event())


def test_source_change_during_model_load_stops_before_processing(isolated, monkeypatch):
    source = isolated.root / "source.mp4"
    make_clip(source)
    window = isolated.create()
    window.import_files([str(source)])
    job = copy.deepcopy(window.jobs[0])
    destination = isolated.root / "must-not-exist.mp4"
    calls = []
    def replace_while_loading(*_):
        replace_source(source)
        return SimpleNamespace(receipt=lambda: {})
    monkeypatch.setattr(desktop, "Model", replace_while_loading)
    monkeypatch.setattr(desktop, "pack_path", lambda *_: isolated.root)
    monkeypatch.setattr(desktop, "process_video", lambda *args: calls.append(args))
    worker = desktop.Worker(job, destination)
    terminal = []
    worker.finished_job.connect(terminal.append)
    worker.run()
    assert not calls and not destination.exists()
    assert terminal[0]["status"] == "failed" and terminal[0]["source_changed"]
    worker.deleteLater()


def test_rejected_import_never_reaches_media_player_even_after_settings_or_watch(isolated, monkeypatch):
    path = isolated.root / "playlist-disguised-as.mp4"
    path.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nfile.ts\n#EXT-X-ENDLIST\n")
    error = "Playlists and streaming manifests are unsupported. Import a self-contained local video file."
    monkeypatch.setattr(desktop, "inspect_source", lambda _: (_ for _ in ()).throw(ValueError(error)))
    window = isolated.create()
    loads = []
    monkeypatch.setattr(window.compare, "load", lambda *args: loads.append(args))
    window.import_files([str(path)])
    window.watch_selected_source()
    window.scale.setCurrentIndex(1)
    assert not loads and window.jobs[0]["error"] == error
    assert window.compare.original is None and window.compare.result is None


def test_frame_reader_closes_manifest_container_before_rejecting(tmp_path, monkeypatch):
    path = tmp_path / "disguised.mp4"
    path.write_bytes(b"A mock demuxer recognizes this as a playlist")
    closed = []
    container = SimpleNamespace(format=SimpleNamespace(name="hls"), close=lambda: closed.append(True))
    monkeypatch.setattr(desktop.av, "open", lambda *args, **kwargs: container)
    with pytest.raises(ValueError, match="Playlists"):
        desktop.FrameReader(path)
    assert closed == [True]


@pytest.mark.parametrize("header", [b"#EXTM3U\n", b"\xef\xbb\xbf #EXTM3U\n", b"ffconcat version 1.0\n", b'<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011">'])
def test_disguised_manifest_rejected_before_demux(tmp_path, monkeypatch, header):
    path = tmp_path / "misleading.mp4"
    path.write_bytes(header)
    calls = []
    monkeypatch.setattr(desktop, "probe", lambda *_: calls.append("probe"))
    monkeypatch.setattr(desktop.av, "open", lambda *_a, **_kw: calls.append("open"))
    with pytest.raises(ValueError, match="Playlists"):
        desktop.inspect_source(path)
    with pytest.raises(ValueError, match="Playlists"):
        desktop.FrameReader(path)
    assert not calls


def test_replacement_during_reader_open_is_cleared_before_comparison_returns(isolated, monkeypatch):
    window, job, source, result = saved_pair(isolated, "output")
    real_load = window.compare.load
    def mutate_after_open(*args):
        real_load(*args)
        if len(args) == 2:
            replace_source(source)
    monkeypatch.setattr(window.compare, "load", mutate_after_open)
    window.select_job(0)
    assert job["source_changed"] and window.compare.result is None
    assert window.compare.left.rgb is None and window.compare.right.rgb is None


def test_hash_cancellation_does_not_reclassify_healthy_files_as_changed(isolated, monkeypatch):
    window, job, source, result = saved_pair(isolated, "output")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        desktop.checked_source_hash(job, cancel)
    with pytest.raises(InterruptedError):
        desktop._hash_result(result, job["output_meta"]["identity"], cancel)
    model_calls = []
    monkeypatch.setattr(desktop, "Model", lambda *args: model_calls.append(args))
    worker = desktop.Worker(job, isolated.root / "cancelled.mp4")
    worker.cancel_event.set()
    terminal = []
    worker.finished_job.connect(terminal.append)
    worker.run()
    assert terminal[0]["status"] == "cancelled" and not terminal[0].get("source_changed")
    assert not model_calls and desktop.source_identity(source) == job["source_identity"]
    worker.deleteLater()


def test_smoke_output_uses_existing_receipt_and_background_verification(isolated, monkeypatch):
    window, job, source, result = saved_pair(isolated, "output")
    job.pop("source_sha256")
    job.pop("output_meta")
    window._verified_comparisons.clear()
    calls = []
    real = desktop.verify_comparison
    def observed(*args):
        calls.append(threading.get_ident())
        return real(*args)
    monkeypatch.setattr(desktop, "verify_comparison", observed)
    desktop.attach_smoke_output(window, result)
    settle_sources(window, isolated.app)
    assert calls and all(value != threading.get_ident() for value in calls)
    assert window.compare.result is not None and job["status"] == "complete"


def test_late_worker_completion_after_close_saves_output_without_reopening_or_next_job(isolated, monkeypatch):
    from PySide6.QtCore import QThread, Signal
    entered = threading.Event()
    instances = []
    class CompletingWorker(QThread):
        progress = Signal(dict)
        finished_job = Signal(dict)
        def __init__(self, job, destination, preview=False):
            super().__init__()
            self.job, self.destination = copy.deepcopy(job), Path(destination)
            self.cancel_event = threading.Event()
            instances.append(self)
        def run(self):
            entered.set()
            assert self.cancel_event.wait(3)
            shutil.copyfile(self.job["source"], self.destination)
            control = copy.deepcopy(self.job)
            metadata = attest_ui_artifact(control, self.destination, "output")
            self.finished_job.emit({"status": "complete", "path": str(self.destination), "seconds": .01,
                "source_identity": control["source_identity"], "source_sha256": control["source_sha256"],
                "artifact_meta": metadata})
    monkeypatch.setattr(desktop, "Worker", CompletingWorker)
    monkeypatch.setattr(desktop.QMessageBox, "question", lambda *_: desktop.QMessageBox.StandardButton.Yes)
    first, second = isolated.root / "first.mp4", isolated.root / "second.mp4"
    make_clip(first)
    make_clip(second)
    window = isolated.create()
    window.import_files([str(first), str(second)])
    window.start_button.click()
    pump_until(isolated.app, entered.is_set)
    worker = window.worker
    window.close()
    assert not worker.isRunning() and window._closing
    isolated.app.processEvents()
    isolated.app.processEvents()
    assert window.compare.original is None and window.compare.result is None
    assert len(instances) == 1 and window.worker is None and not window.batch_running
    assert window.jobs[0]["status"] == "complete" and Path(window.jobs[0]["output"]).is_file()
    saved = json.loads((window.data / "queue.json").read_text())
    assert saved[0]["status"] == "complete" and saved[0]["output_meta"]
    assert window.jobs[1]["status"] == "queued"


def test_worker_finishing_in_close_confirmation_does_not_dereference_cleared_worker(isolated, stub_worker, monkeypatch):
    source = isolated.root / "source.mp4"
    make_clip(source)
    window = isolated.create()
    window.import_files([str(source)])
    window.start_button.click()
    worker = window.worker
    def finish_during_dialog(*_):
        worker.finish()
        assert window.worker is None
        return desktop.QMessageBox.StandardButton.Yes
    monkeypatch.setattr(desktop.QMessageBox, "question", finish_during_dialog)
    window.close()
    isolated.app.processEvents()
    assert window._closing and window.worker is None
    assert window.compare.original is None and window.compare.result is None
    assert window.jobs[0]["status"] == "complete"


def test_smoke_waits_past_old_fixed_delay_for_verified_result_and_painted_pixels(isolated, monkeypatch):
    from PySide6.QtTest import QTest
    window, job, source, result = saved_pair(isolated, "output")
    real = desktop.verify_comparison
    release = threading.Event()
    def delayed(*args):
        assert release.wait(4)
        return real(*args)
    monkeypatch.setattr(desktop, "verify_comparison", delayed)
    window._verified_comparisons.clear()
    window.select_job(0)
    codes = []
    screenshot = isolated.root / "slow-smoke.png"
    capture = desktop.SmokeCapture(window, screenshot, result, codes.append, timeout=5)
    try:
        QTest.qWait(1600)
        assert not codes and not screenshot.exists() and window.compare.result is None
    finally:
        release.set()
    pump_until(isolated.app, lambda: bool(codes))
    assert codes == [0] and capture.finished
    assert screenshot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert window.compare.left.rgb is not None and window.compare.right.rgb is not None


@pytest.mark.parametrize("missing", ["output", "receipt"])
def test_smoke_run_returns_nonzero_for_missing_requested_input_or_receipt(isolated, monkeypatch, missing):
    window, job, source, result = saved_pair(isolated, "output")
    if missing == "output":
        result.unlink()
    else:
        Path(str(result) + ".receipt.json").unlink()
    monkeypatch.setattr(desktop, "MainWindow", lambda: window)
    args = SimpleNamespace(files=[str(source)], ui_smoke_output=result,
                           ui_smoke_screenshot=isolated.root / "must-not-exist.png")
    assert desktop.run(args) == 1
    assert not args.ui_smoke_screenshot.exists() and window._closing


def test_smoke_rejects_changed_output_from_background_verifier(isolated):
    window, job, source, result = saved_pair(isolated, "output")
    result.write_bytes(result.read_bytes()+b"changed")
    desktop.attach_smoke_output(window, result)
    codes = []
    screenshot = isolated.root / "invalid-smoke.png"
    capture = desktop.SmokeCapture(window, screenshot, result, codes.append, timeout=2)
    pump_until(isolated.app, lambda: bool(codes))
    assert codes == [1] and not screenshot.exists()
    assert window.compare.result is None


def test_smoke_source_only_captures_real_decoded_frame(isolated):
    source = isolated.root / "source-only.mp4"
    make_clip(source)
    window = isolated.create()
    window.import_files([str(source)])
    codes = []
    screenshot = isolated.root / "source-only.png"
    capture = desktop.SmokeCapture(window, screenshot, None, codes.append, timeout=2)
    pump_until(isolated.app, lambda: bool(codes))
    assert codes == [0] and screenshot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert window.compare.original is not None and window.compare.result is None


def test_smoke_failure_to_save_png_returns_nonzero(isolated, monkeypatch):
    window, job, source, result = saved_pair(isolated, "output")
    monkeypatch.setattr(window, "grab", lambda: SimpleNamespace(isNull=lambda: False, save=lambda *_: False))
    codes = []
    capture = desktop.SmokeCapture(window, isolated.root / "not-saved.png", result, codes.append, timeout=2)
    pump_until(isolated.app, lambda: bool(codes))
    assert codes == [1]


def test_smoke_rechecks_source_after_seek_and_paint_wait(isolated):
    window, job, source, result = saved_pair(isolated, "output")
    codes = []
    screenshot = isolated.root / "post-paint-change.png"
    capture = desktop.SmokeCapture(window, screenshot, result, codes.append, timeout=2)
    capture.poll()  # Verified and seeked; capture is pending on the paint timer.
    replace_source(source)
    pump_until(isolated.app, lambda: bool(codes))
    assert codes == [1] and not screenshot.exists()


def test_smoke_pending_verifier_has_bounded_timeout_and_can_be_reaped(isolated, monkeypatch):
    window, job, source, result = saved_pair(isolated, "output")
    release = threading.Event()
    real = desktop.verify_comparison
    def delayed(*args):
        assert release.wait(3)
        return real(*args)
    monkeypatch.setattr(desktop, "verify_comparison", delayed)
    window._verified_comparisons.clear()
    window.select_job(0)
    codes = []
    screenshot = isolated.root / "timeout.png"
    capture = desktop.SmokeCapture(window, screenshot, result, codes.append, timeout=.1)
    try:
        pump_until(isolated.app, lambda: bool(codes))
        assert codes == [1] and not screenshot.exists()
    finally:
        release.set()
    settle_sources(window, isolated.app)


@pytest.mark.parametrize("boundary", ["before_metadata", "inside_metadata_hash"])
@pytest.mark.parametrize("preview", [False, True])
def test_postcommit_cancellation_preserves_unverified_path_in_queue(isolated, monkeypatch, boundary, preview):
    source = isolated.root / "source.mp4"
    make_clip(source)
    window = isolated.create()
    window.import_files([str(source)])
    job = window.jobs[0]
    destination = isolated.root / "committed-before-cancel.mp4"
    class NearestControl:
        def enhance(self, rgb, preset, scale, cancel=None):
            return np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)
        def receipt(self):
            return {"test_only_nearest_neighbor_control": True, "no_neural_inference": True}
    monkeypatch.setattr(desktop, "Model", lambda *_: NearestControl())
    monkeypatch.setattr(desktop, "pack_path", lambda *_: isolated.root)
    worker = desktop.Worker(job, destination, preview=preview)
    if boundary == "before_metadata":
        real_metadata = desktop.artifact_metadata
        def cancel_before_metadata(path, receipt, cancel):
            assert Path(path).is_file() and Path(str(path) + ".receipt.json").is_file()
            cancel.set()
            return real_metadata(path, receipt, cancel)
        monkeypatch.setattr(desktop, "artifact_metadata", cancel_before_metadata)
    else:
        real_open = Path.open
        class CancellingReader:
            def __init__(self, handle):
                self.handle = handle
            def __enter__(self):
                return self
            def __exit__(self, *_):
                self.handle.close()
            def fileno(self):
                return self.handle.fileno()
            def read(self, *args):
                data = self.handle.read(*args)
                if data:
                    worker.cancel_event.set()
                return data
        def cancel_after_first_result_chunk(path, *args, **kwargs):
            handle = real_open(path, *args, **kwargs)
            if Path(path) == destination and args and args[0] == "rb":
                return CancellingReader(handle)
            return handle
        monkeypatch.setattr(Path, "open", cancel_after_first_result_chunk)
    terminal = []
    worker.finished_job.connect(terminal.append)
    worker.run()
    assert len(terminal) == 1 and terminal[0]["status"] == "cancelled"
    result = terminal[0]
    receipt = json.loads(Path(str(destination) + ".receipt.json").read_text())
    proof = {"boundary": boundary, "preview": preview, "model": receipt["model"], "terminal": result,
             "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
             "output_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
             "media_validation": receipt["validation"]}
    (isolated.root / "postcommit-control.json").write_text(json.dumps(proof, indent=2))
    assert result.get("preserved_artifact") == str(destination)
    assert not result.get("artifact_meta") and "not marked complete" in result["error"]
    window.active_id, window.preview_running = job["id"], preview
    job["status"] = "previewing" if preview else "processing"
    window.job_done(result)
    assert job["status"] == "cancelled" and "not marked complete" in window.status.text()
    assert job["preserved_artifacts"][-1]["path"] == str(destination)
    assert job["preserved_artifacts"][-1]["kind"] == ("preview" if preview else "output")
    assert not job.get("preview_meta") and not job.get("output_meta")
    assert destination.is_file() and Path(str(destination) + ".receipt.json").is_file()
    saved = json.loads((window.data / "queue.json").read_text())
    assert saved[0]["preserved_artifacts"] == job["preserved_artifacts"]
    assert window._saved_job(saved[0])["preserved_artifacts"] == job["preserved_artifacts"]
    window.batch_running = True
    window.next_job()
    assert not window.batch_running and "not marked complete" in window.status.text()
    worker.deleteLater()


def test_failure_before_commit_does_not_adopt_preexisting_destination(isolated, monkeypatch):
    source, destination = isolated.root / "source.mp4", isolated.root / "existing.mp4"
    make_clip(source)
    make_clip(destination, (20, 180, 20))
    before = destination.read_bytes()
    window = isolated.create()
    window.import_files([str(source)])
    monkeypatch.setattr(desktop, "Model", lambda *_: SimpleNamespace(receipt=lambda: {}))
    monkeypatch.setattr(desktop, "pack_path", lambda *_: isolated.root)
    worker = desktop.Worker(window.jobs[0], destination)
    terminal = []
    worker.finished_job.connect(terminal.append)
    worker.run()
    assert terminal[0]["status"] == "failed" and "preserved_artifact" not in terminal[0]
    assert destination.read_bytes() == before and not Path(str(destination) + ".receipt.json").exists()
    worker.deleteLater()


@pytest.mark.parametrize("record", [None, {}, [{"path": "saved.mp4", "kind": "output", "verified": True, "reason": "wrong"}],
                                  [{"path": "saved.mp4", "kind": "output", "verified": False, "reason": None}]])
def test_saved_unverified_artifact_schema_fails_closed(isolated, record):
    source = isolated.root / "source.mp4"
    make_clip(source)
    window = isolated.create()
    window.import_files([str(source)])
    job = copy.deepcopy(window.jobs[0])
    job["preserved_artifacts"] = record
    with pytest.raises(ValueError, match="unverified artifact"):
        window._saved_job(job)

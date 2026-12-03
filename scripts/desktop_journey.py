#!/usr/bin/env python3
"""Record an actual source-app Qt journey with real, local Nomos inference.

Import and workflow controls are driven through real Qt dialogs and QtTest
widget clicks/keyboard events.
An owned Xvfb and an owned continuous x11grab recorder are reaped on exit.
No Topaz, native macOS, audible playback or blind-quality result is claimed.
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import errno
from fractions import Fraction
import hashlib
import importlib
import json
import os
from pathlib import Path
import select
import resource
import signal
import socket
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def source_hashes():
    return {str(p.relative_to(ROOT)): digest(p) for p in sorted((ROOT / "magic_upscale").glob("*.py"))}


def linux_memory():
    if sys.platform != "linux":
        return None
    values = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        key, _, raw = line.partition(":")
        if key in ("VmHWM", "VmRSS"):
            amount, unit = raw.split()
            if unit != "kB":
                raise ValueError("Unexpected Linux proc memory unit")
            values[key + "_bytes"] = int(amount) * 1024
    return {"rusage_self_maxrss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
            **values}


def attest_runtime_imports():
    result = {}
    for name in ("__init__", "__main__", "app", "color", "media", "model"):
        module_name = "magic_upscale" if name == "__init__" else "magic_upscale." + name
        module = importlib.import_module(module_name)
        path = Path(module.__file__).resolve(strict=True)
        if path.parent != (ROOT / "magic_upscale").resolve(strict=True):
            raise RuntimeError(f"Runtime import escaped the selected app root: {module_name}: {path}")
        result[module_name] = {"path": str(path), "sha256": digest(path)}
    return result


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def wait_for_owned_x11(read_fd, process, timeout=15, socket_directory=Path("/tmp/.X11-unix")):
    """Read the complete displayfd line and connect to its live UNIX socket.

    Xvfb writes digits and newline separately. Closing the pipe after a partial
    digits-only read can make its newline write fail with EPIPE and kill it.
    The caller keeps the read end open until this bounded handshake completes.
    """
    started = time.monotonic()
    deadline = started + timeout
    data = bytearray()
    while b"\n" not in data:
        if process.poll() is not None:
            raise RuntimeError(f"Owned Xvfb exited before a complete display announcement (exit {process.returncode}).")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("Owned Xvfb timed out before a complete newline-terminated display announcement.")
        if not select.select([read_fd], [], [], min(remaining, 0.1))[0]:
            continue
        chunk = os.read(read_fd, 64)
        if not chunk:
            raise RuntimeError(f"Owned Xvfb display pipe closed before newline (partial bytes {bytes(data)!r}).")
        data.extend(chunk)
        if len(data) > 32:
            raise RuntimeError("Owned Xvfb returned an oversized display announcement.")
    # No whitespace stripping: EOF/partial digits, extra lines and trailing
    # garbage must not be accepted as a complete readiness announcement.
    if not data.endswith(b"\n") or not data[:-1].isdigit():
        raise RuntimeError(f"Owned Xvfb returned a malformed display announcement: {bytes(data)!r}.")
    number = data[:-1].decode("ascii")
    socket_path = socket_directory / f"X{number}"
    last_error = None
    while True:
        if process.poll() is not None:
            raise RuntimeError(f"Owned Xvfb exited before its UNIX display socket was ready (exit {process.returncode}).")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Owned Xvfb UNIX display socket did not become ready within {timeout}s: {socket_path}; {last_error}")
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(min(remaining, 0.1))
                client.connect(str(socket_path))
        except (FileNotFoundError, ConnectionRefusedError, socket.timeout) as exc:
            last_error = str(exc)
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ECONNREFUSED, errno.EAGAIN, errno.EINTR):
                raise RuntimeError(f"Owned Xvfb UNIX socket readiness failed: {exc}") from exc
            last_error = str(exc)
        else:
            if process.poll() is not None:
                raise RuntimeError("Owned Xvfb exited immediately after its UNIX socket connection.")
            return {"display": f":{number}", "announcement": data.decode("ascii"),
                    "unix_socket": str(socket_path), "unix_socket_connected": True,
                    "server_alive": True, "ready_seconds": time.monotonic() - started}
        select.select([], [], [], min(0.02, max(0, deadline - time.monotonic())))


class Journey:
    def __init__(self, args):
        self.args = args
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        # XDG paths must be absolute. Qt ignores relative XDG directories and
        # could otherwise select the user's ordinary application profile.
        self.directory = (args.directory or ROOT.parent / "evidence/desktop-journey" / stamp).resolve()
        self.directory.mkdir(parents=True, exist_ok=False)
        self.exports = self.directory / "exports"
        self.exports.mkdir()
        self.started = time.monotonic()
        self.memory_at_start = linux_memory()
        self.xvfb = self.recorder = self.window = None
        self.logs = []
        self.pending_error = None
        self.active_progress = {}
        self.receipt = {"schema_version": 1, "started_at_utc": utc(), "status": "running",
                        "source_files": source_hashes(), "journey_script_sha256": digest(__file__),
                        "fixture": str(args.fixture.resolve()), "input_sha256": digest(args.fixture),
                        "environment": {"os": sys.platform, "implementation": "Actual source Qt app, real CPU Nomos inference, two worker threads.",
                                        "network_isolation": "Not asserted by this UI journey; separate offline-install test required.",
                                        "topaz": "untested", "native_macos": "untested", "audible_playback": "unverified on Xvfb"},
                        "import_method": "Actual Import videos button and Qt file picker, driven through QtTest.",
                        "interactions": [], "captures": [], "processes": {}, "checks": {}}
        self.record("journey_created")

    def record(self, action, **detail):
        item = {"at_utc": utc(), "elapsed_seconds": round(time.monotonic() - self.started, 3),
                "action": action, **detail}
        self.receipt["interactions"].append(item)
        atomic_json(self.directory / "journey.json", self.receipt)
        print(json.dumps(item), flush=True)

    def owned_process(self, name, command, **kwargs):
        logfile = (self.directory / f"{name}.log").open("wb")
        self.logs.append(logfile)
        process = subprocess.Popen(command, stdout=logfile, stderr=logfile, start_new_session=True, **kwargs)
        self.receipt["processes"][name] = {"pid": process.pid, "parent_pid": os.getpid(), "command": command, "started_at_utc": utc()}
        return process

    def start_display(self):
        read_fd, write_fd = os.pipe2(os.O_CLOEXEC)
        try:
            command = ["Xvfb", "-displayfd", str(write_fd), "-screen", "0", "1440x1000x24", "-nolisten", "tcp", "-noreset"]
            self.xvfb = self.owned_process("xvfb", command, pass_fds=(write_fd,))
            os.close(write_fd)
            write_fd = None
            readiness = wait_for_owned_x11(read_fd, self.xvfb)
        finally:
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)
        self.display = readiness["display"]
        os.environ["DISPLAY"] = self.display
        os.environ["QT_QPA_PLATFORM"] = "xcb"
        for variable, name in (("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                               ("XDG_CONFIG_HOME", "config"), ("XDG_RUNTIME_DIR", "runtime")):
            path = self.directory / name
            path.mkdir(mode=0o700)
            os.environ[variable] = str(path)
        self.record("owned_display_ready", **readiness)

    def preflight_runtime(self):
        # QApplication aborts the process, bypassing finally, when an xcb
        # dependency is absent. Load its shared library before owning any
        # display/recorder so this known failure remains a clean receipt.
        self.receipt["runtime_imports"] = attest_runtime_imports()
        self.receipt["app_root"] = str(ROOT)
        self.receipt["helper_root"] = str(ROOT)
        from PySide6 import __file__ as pyside_file
        plugin = Path(pyside_file).resolve().parent / "Qt/plugins/platforms/libqxcb.so"
        try:
            ctypes.CDLL(str(plugin))
        except OSError as exc:
            raise RuntimeError(
                f"Actual X11 Qt runtime is unavailable: {exc}. Install/provide its missing X11 library "
                "(Ubuntu libxcb-cursor0 provides libxcb-cursor.so.0) before capturing the real desktop. "
                "No offscreen substitute is used."
            ) from exc
        self.record("actual_x11_runtime_preflight_passed", plugin=str(plugin))

    def start_recording(self):
        self.recording = self.directory / "continuous-desktop.mp4"
        command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-f", "x11grab",
                   "-draw_mouse", "1", "-framerate", "8", "-video_size", "1440x1000", "-i", self.display,
                   "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-threads", "2",
                   "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.recording)]
        self.recorder = self.owned_process("recorder", command, stdin=subprocess.DEVNULL)
        self.record("continuous_capture_started", path=str(self.recording), audio="Desktop recording is silent; export audio is verified separately.")

    def capture(self, name):
        # State changes and popup closure can precede X11 paint delivery.
        self.app.processEvents()
        self.QTest.qWait(150)
        path = self.directory / f"{name}.png"
        count = 2
        while path.exists():
            path = self.directory / f"{name}-{count:02d}.png"
            count += 1
        if not self.app.primaryScreen().grabWindow(0).save(str(path)):
            raise RuntimeError(f"Cannot capture actual Xvfb screen: {path}")
        self.receipt["captures"].append({"path": str(path), "sha256": digest(path), "at_utc": utc(),
                                         "elapsed_seconds": round(time.monotonic() - self.started, 3),
                                         "method": "Actual QScreen X11 desktop capture, not a rendered mockup."})
        self.record("desktop_captured", path=str(path))

    def wait_for(self, label, predicate, timeout=600):
        deadline = time.monotonic() + timeout
        while not predicate():
            if self.pending_error:
                raise self.pending_error
            if self.recorder.poll() is not None:
                raise RuntimeError(f"Continuous recorder stopped unexpectedly: {self.recorder.returncode}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out after {timeout}s waiting for {label}. UI status: {self.window.status.text()}")
            self.QTest.qWait(100)

    def wait_verified_comparison(self, job, kind, timeout=30):
        """Wait on the real asynchronous gate; never seed its approval cache."""
        from magic_upscale.app import comparison_key
        started = time.monotonic()
        observations = []

        def ready():
            window = self.window
            if job["status"] == "failed":
                raise RuntimeError(job.get("error") or "The saved comparison failed verification")
            active = bool(window.source_verifier or window._pending_source_verification)
            state = {"verification_active": active, "displayed": bool(window._displayed_artifact)}
            if not observations or state != observations[-1]:
                observations.append(state)
            if active:
                return False
            key = comparison_key(job, kind)
            shown = window._displayed_artifact
            return bool(shown and shown["job_id"] == job["id"] and shown["kind"] == kind
                        and Path(shown["path"]).resolve() == Path(job[kind]).resolve() and shown["key"] == key
                        and window.compare.original is not None and window.compare.result is not None
                        and window.compare.original_path == Path(job["source"])
                        and str(window.compare.result.container.name) == job[kind]
                        and window.compare.left.rgb is not None and window.compare.right.rgb is not None)

        self.wait_for("actual verified " + kind + " comparison", ready, timeout=timeout)
        self.record("actual_comparison_verification_settled", job_id=job["id"], kind=kind,
                    path=job[kind], key=comparison_key(job, kind), observations=observations,
                    wait_seconds=time.monotonic() - started,
                    approval_method="Actual application SourceVerifier or real Worker attestation; no cache approval or verifier stub supplied by helper.")

    def click(self, widget, label, position=None):
        if not widget.isVisible() or not widget.isEnabled():
            raise RuntimeError(f"Cannot click hidden or disabled control: {label}")
        position = position or widget.rect().center()
        global_point = widget.mapToGlobal(position)
        self.QCursor.setPos(global_point)
        self.record("qt_test_click", control=label, global_xy=[global_point.x(), global_point.y()])
        self.QTest.mouseClick(widget, self.Qt.MouseButton.LeftButton, pos=position, delay=100)
        self.QTest.qWait(180)
        if self.pending_error:
            raise self.pending_error

    def watch_worker(self, phase):
        worker = self.window.worker
        if worker is None:
            raise RuntimeError(f"{phase} click did not launch an actual Worker.")
        self.active_progress = {}
        last = [0.0]

        def progress(value):
            self.active_progress = dict(value)
            now = time.monotonic()
            if now - last[0] >= 5 or value.get("phase") in {"complete", "verifying"}:
                self.record("real_worker_progress", journey_phase=phase, **value)
                last[0] = now

        worker.progress.connect(progress)
        worker.finished_job.connect(lambda result: self.record("real_worker_terminal", journey_phase=phase, result=result))
        self.record("real_worker_started", journey_phase=phase, destination=str(worker.destination), preview=worker.preview,
                    model="Actual checksummed Nomos ONNX pack", compute="CPU, two inference threads")
        return worker

    def choose_export_folder(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLineEdit

        def fill_dialog():
            dialog = QApplication.activeModalWidget()
            try:
                if not isinstance(dialog, QFileDialog):
                    raise RuntimeError("Output-folder click did not show a native Qt file dialog.")
                edit = dialog.findChild(QLineEdit, "fileNameEdit")
                if edit is None:
                    raise RuntimeError("Cannot locate output-folder dialog's actual editable path field.")
                self.click(edit, "Output-folder path field")
                self.QTest.keyClick(edit, self.Qt.Key.Key_A, self.Qt.KeyboardModifier.ControlModifier)
                self.QTest.keyClicks(edit, str(self.exports))
                self.record("qt_test_type", control="Output-folder path", value=str(self.exports))
                self.QTest.qWait(300)
                self.capture("02-output-folder-dialog")
                box = dialog.findChild(QDialogButtonBox)
                accept = next((button for button in box.buttons() if box.buttonRole(button) == QDialogButtonBox.ButtonRole.AcceptRole), None)
                if accept is None:
                    raise RuntimeError("Output-folder dialog has no actual accept button.")
                self.click(accept, "Choose output folder")
            except Exception as exc:
                self.pending_error = exc
                if dialog is not None:
                    dialog.reject()

        QTimer.singleShot(500, fill_dialog)
        self.click(self.window.folder_button, "Output folder")
        if self.window.output_directory != self.exports:
            raise RuntimeError("Output folder UI did not save the selected task-owned export path.")
        self.record("output_folder_selected", path=str(self.window.output_directory))

    def import_fixture(self, path=None):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLineEdit

        path = Path(path or self.args.fixture).resolve()

        def fill_dialog():
            dialog = QApplication.activeModalWidget()
            try:
                if not isinstance(dialog, QFileDialog):
                    raise RuntimeError("Import videos did not open the real file picker.")
                edit = dialog.findChild(QLineEdit, "fileNameEdit")
                if edit is None:
                    raise RuntimeError("Import file picker has no editable filename field.")
                self.click(edit, "Import filename field")
                self.QTest.keyClick(edit, self.Qt.Key.Key_A, self.Qt.KeyboardModifier.ControlModifier)
                self.QTest.keyClicks(edit, str(path))
                self.record("qt_test_type", control="Import filename", value=str(path))
                self.capture("00-import-file-picker")
                box = dialog.findChild(QDialogButtonBox)
                accept = next((button for button in box.buttons() if box.buttonRole(button) == QDialogButtonBox.ButtonRole.AcceptRole), None)
                if accept is None:
                    raise RuntimeError("Import file picker has no accept button.")
                self.click(accept, "Open selected video")
            except Exception as exc:
                self.pending_error = exc
                if dialog is not None:
                    dialog.reject()

        QTimer.singleShot(500, fill_dialog)
        self.click(self.window.add_button, "Import videos")
        self.receipt["checks"]["actual_file_picker_import"] = True

    def frame_state(self):
        comparison = self.window.compare
        values = {"clock_seconds": comparison.position, "playing": comparison.playing}
        for name, reader in (("original", comparison.original), ("restored", comparison.result)):
            frame = reader.current or reader.next if reader is not None else None
            values[name] = {"sampled_clock_seconds": reader.last_time if reader is not None else None,
                            "frame_pts": str(frame.pts * Fraction(frame.time_base)) if frame is not None else None}
        return values

    def inspect_pixels(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QDialog, QGraphicsView, QLabel

        def inspect_dialog():
            dialog = QApplication.activeModalWidget()
            try:
                if not isinstance(dialog, QDialog) or "Pixel inspection" not in dialog.windowTitle():
                    raise RuntimeError("Pixel inspection button did not open the real pixel dialog.")
                views = dialog.findChildren(QGraphicsView)
                rectangles = [[view.scene().sceneRect().width(), view.scene().sceneRect().height()] for view in views]
                if len(views) != 2 or rectangles != [[128.0, 128.0], [128.0, 128.0]]:
                    raise RuntimeError(f"Pixel dialog does not show matching native 2x crops: {rectangles}")
                descriptions = [label.text() for label in dialog.findChildren(QLabel)]
                self.record("pixel_dialog_verified", scene_rectangles=rectangles, labels=descriptions)
                self.QTest.qWait(800)
                self.capture("05-native-pixel-dialog")
                self.QTest.keyClick(dialog, self.Qt.Key.Key_Escape)
                self.record("qt_test_key", control="Pixel inspection", key="Escape")
            except Exception as exc:
                self.pending_error = exc
                if dialog is not None:
                    dialog.reject()

        self.click(self.window.compare.left, "Original image crop center")
        QTimer.singleShot(500, inspect_dialog)
        self.click(self.window.compare.crop_button, "Inspect pixels")

    def drive(self):
        try:
            self.run_steps()
            self.receipt["status"] = "passed"
        except Exception as exc:
            self.receipt.update(status="failed", error=str(exc), traceback=traceback.format_exc())
            self.record("journey_failed", error=str(exc))
            try:
                self.capture("failure-desktop")
            except Exception:
                pass
        finally:
            if self.window.worker is not None:
                self.window.worker.cancel_event.set()
                try:
                    self.wait_for("owned worker cleanup", lambda: self.window.worker is None, timeout=120)
                except Exception as exc:
                    self.receipt["worker_cleanup_error"] = str(exc)
            self.record("closing_actual_application", statuses=[job["status"] for job in self.window.jobs])
            self.window.batch_running = False
            self.window.close()
            self.app.quit()

    def run_steps(self):
        window = self.window
        self.capture("00-actual-app-start")
        self.import_fixture()
        self.QTest.qWait(800)
        if len(window.jobs) != 1 or window.jobs[0]["status"] != "ready":
            raise RuntimeError(f"Actual fixture import failed: {window.jobs}")
        if window.current_settings() != {"scale": 2, "preset": "Preserve Detail", "model": "nomos", "provider": "cpu"}:
            raise RuntimeError("The isolated app did not start with the required Nomos 2x CPU preset.")
        self.capture("01-imported-cgi-source")
        self.choose_export_folder()
        self.click(window.preview_button, "Generate 2s preview")
        preview_worker = self.watch_worker("preview")
        preview_path = Path(preview_worker.destination)
        self.wait_for("real preview completion", lambda: window.worker is None, timeout=self.args.timeout)
        job = window.jobs[0]
        if job["status"] != "ready" or job.get("preview") != str(preview_path):
            raise RuntimeError(f"Actual preview failed: {job.get('error')} / {job['status']}")
        self.wait_verified_comparison(job, "preview")
        preview_receipt = json.loads(Path(str(preview_path) + ".receipt.json").read_text())
        if preview_receipt["preview_seconds"] != 2.0 or not preview_receipt["validation"]["timing_preserved"]:
            raise RuntimeError("Actual preview has no verified 2-second media receipt.")
        self.receipt["preview"] = {"path": str(preview_path), "sha256": digest(preview_path), "receipt": preview_receipt}
        pane_widths = [window.compare.left.width(), window.compare.right.width()]
        if abs(pane_widths[0] - pane_widths[1]) > 1:
            raise RuntimeError(f"Comparison panes have unequal layout widths: {pane_widths}")
        self.record("equal_comparison_panes_verified", widths=pane_widths)
        self.capture("03-real-preview-ready")
        self.click(window.compare.play_button, "Play synchronized comparison")
        self.QTest.qWait(500)
        first = self.frame_state()
        self.QTest.qWait(500)
        second = self.frame_state()
        for state in (first, second):
            if not state["playing"] or state["original"] != state["restored"]:
                raise RuntimeError(f"Source and actual preview do not share the same presentation instant: {state}")
        if second["clock_seconds"] <= first["clock_seconds"]:
            raise RuntimeError("Actual comparison playback clock did not advance.")
        self.record("synchronized_playback_verified", samples=[first, second])
        self.capture("04-synchronized-playback")
        self.click(window.compare.play_button, "Pause synchronized comparison")
        before_step = window.compare.position
        self.click(window.compare.step_button, "Next frame")
        if window.compare.position <= before_step or self.frame_state()["original"] != self.frame_state()["restored"]:
            raise RuntimeError("Next frame did not advance both actual decoded videos together.")
        self.record("frame_step_verified", state=self.frame_state())
        self.inspect_pixels()
        self.click(window.start_button, "Upscale batch, first attempt")
        canceled_worker = self.watch_worker("cancel_attempt")
        canceled_destination = Path(canceled_worker.destination)
        self.wait_for("first real inference frame before cancellation", lambda: self.active_progress.get("frames", 0) >= 1 or window.worker is None, timeout=90)
        if window.worker is None:
            raise RuntimeError("Batch stopped before an actual in-progress cancellation could be tested.")
        self.capture("06-active-real-batch")
        self.click(window.cancel_button, "Cancel active file")
        if not canceled_worker.cancel_event.is_set():
            raise RuntimeError("Cancel click did not set the real worker's cancellation event.")
        self.wait_for("active cancellation", lambda: window.worker is None, timeout=120)
        if window.jobs[0]["status"] != "cancelled" or canceled_destination.exists() or Path(str(canceled_destination) + ".receipt.json").exists():
            raise RuntimeError("Canceled attempt did not retain a canceled state with no final export/receipt.")
        if list(self.exports.glob(".*.partial-*")):
            raise RuntimeError("Canceled attempt left a partial export in the isolated output folder.")
        self.record("cancel_verified", canceled_destination=str(canceled_destination), final_file_exists=False)
        self.capture("07-canceled-file")
        self.click(window.retry_button, "Retry canceled file")
        if window.jobs[0]["status"] != "ready":
            raise RuntimeError("Retry click did not return the canceled file to Ready.")
        self.click(window.start_button, "Upscale batch, retry")
        retry = self.watch_worker("retry_export")
        if Path(retry.destination) == canceled_destination:
            raise RuntimeError("Retry reused the canceled attempt's output name.")
        self.wait_for("real retry export completion", lambda: window.worker is None, timeout=self.args.timeout)
        if window.jobs[0]["status"] != "complete":
            raise RuntimeError(f"Actual retry export failed: {window.jobs[0].get('error')}")
        self.wait_verified_comparison(window.jobs[0], "output")
        exported = Path(window.jobs[0]["output"])
        receipt = json.loads(Path(str(exported) + ".receipt.json").read_text())
        if (receipt["source_sha256"] != self.receipt["input_sha256"] or
                receipt["output_sha256"] != digest(exported) or digest(self.args.fixture) != self.receipt["input_sha256"]):
            raise RuntimeError("Final source/output hashes do not match the actual successful export receipt.")
        if not all(receipt["validation"].get(key) for key in ("decoded", "timing_preserved", "audio_bitstream_preserved")):
            raise RuntimeError("Final export has incomplete media correctness validation.")
        self.receipt["export"] = {"path": str(exported), "sha256": digest(exported), "receipt": receipt}
        self.receipt["checks"].update(real_preview=True, synchronized_playback=True, native_pixel_dialog=True,
                                       active_cancel=True, retry=True, final_export=True, original_unchanged=True)
        self.record("final_export_verified", path=str(exported), frames=receipt["frames"], source_sha256=receipt["source_sha256"], output_sha256=receipt["output_sha256"], status=window.jobs[0]["status"])
        self.capture("08-retry-export-complete")
        self.QTest.qWait(1200)
        self.verify_review_state()

    def verify_review_state(self):
        """Real worker and widget regressions after the first complete export."""
        from PySide6.QtWidgets import QPushButton
        window = self.window
        job = window.jobs[0]
        original_export = job["output"]
        original_receipt = Path(str(original_export) + ".receipt.json")
        original_hashes = (digest(original_export), digest(original_receipt))
        self.click(window.preview_button, "Regenerate preview for completed file")
        self.watch_worker("completed_file_preview")
        if any(control.isEnabled() for control in (window.preset, window.scale, window.model, window.provider)):
            raise RuntimeError("Parameters remain editable during an active worker.")
        self.wait_for("completed-file preview", lambda: window.worker is None, timeout=self.args.timeout)
        if job["status"] != "complete" or job["output"] != original_export:
            raise RuntimeError("A preview changed the completed export state.")
        self.wait_verified_comparison(job, "preview")
        if (digest(original_export), digest(original_receipt)) != original_hashes:
            raise RuntimeError("Regenerating a preview changed the completed export or its receipt.")
        self.click(window.start_button, "Batch with completed file only")
        if window.worker is not None or job["status"] != "complete":
            raise RuntimeError("An unchanged completed export was queued again.")
        self.capture("09-completed-preview-preserves-export")
        self.click(window.scale, "Output scale selector")
        popup = window.scale.view()
        self.QTest.keyClick(popup, self.Qt.Key.Key_End)
        self.QTest.keyClick(popup, self.Qt.Key.Key_Return)
        self.app.processEvents()
        self.QTest.qWait(200)
        if popup.isVisible() or self.app.activePopupWidget() is not None:
            raise RuntimeError("The actual output scale popup did not close after commit")
        if (job["scale"] != 4 or job["status"] != "ready" or window.compare.result is not None
                or window.compare.right.rgb is not None or "preview" in job):
            raise RuntimeError("Changed output settings left an old preview visible.")
        self.capture("10-changed-settings-clear-old-preview")
        phone = ROOT.parent / "fixtures/frozen/compressed-phone.mp4"
        self.import_fixture(phone)
        if len(window.jobs) != 2:
            raise RuntimeError("The second real file-picker import did not add a queue item.")
        item = window.list.item(0)
        self.click(window.list.viewport(), "Select earlier completed-source queue item", window.list.visualItemRect(item).center())
        self.click(window.cancel_button, "Cancel ready file after settings change")
        remove = next(button for button in window.findChildren(QPushButton) if button.text() == "Remove finished files")
        self.click(remove, "Remove finished files, retain phone")
        if (len(window.jobs) != 1 or window.selected()["source"] != str(phone)
                or window.file_title.text() != phone.name or window.compare.original_path != phone
                or window.compare.left.rgb.shape[:2] != (384, 216)):
            raise RuntimeError("Removing a selected file left another video's title or pixels.")
        self.capture("11-removal-selects-correct-phone")
        self.click(window.cancel_button, "Cancel final ready phone")
        self.click(remove, "Remove final canceled file")
        if window.jobs or window.compare.original is not None or window.compare.left.rgb is not None:
            raise RuntimeError("The empty queue retained a removed video.")
        self.capture("12-empty-queue-clears-video")
        self.receipt["checks"].update(completed_preview_preserves_export=True, active_parameters_locked=True,
                                       changed_settings_clear_old_preview=True, removed_selection_updates_video=True,
                                       empty_queue_clears_video=True)
        self.record("review_state_regressions_verified")

    def run_gui(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtGui import QCursor
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from magic_upscale.app import MainWindow, STYLE
        self.Qt, self.QTest, self.QCursor = Qt, QTest, QCursor
        self.app = QApplication([])
        self.app.setApplicationName("Magic Upscale")
        self.app.setOrganizationName("Magic Hour")
        self.app.setStyle("Fusion")
        self.app.setStyleSheet(STYLE)
        self.window = MainWindow()
        self.window.move(70, 70)
        self.window.show()
        self.start_recording()
        QTimer.singleShot(1000, self.drive)
        self.app.exec()

    def stop_owned(self, name, process, initial_signal=signal.SIGTERM):
        if process is None:
            return
        if process.poll() is None:
            process.send_signal(initial_signal)
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        self.receipt["processes"][name].update(exit_code=process.returncode, reaped=True, ended_at_utc=utc())

    def finish(self):
        self.stop_owned("recorder", self.recorder, signal.SIGINT)
        self.stop_owned("xvfb", self.xvfb)
        for handle in self.logs:
            handle.close()
        self.receipt["ended_at_utc"] = utc()
        self.receipt["elapsed_seconds"] = time.monotonic() - self.started
        if sys.platform == "linux":
            memory = linux_memory()
            self.receipt["desktop_process_peak_memory"] = {
                "method": "Linux /proc/self/status VmHWM; raw resource.getrusage(resource.RUSAGE_SELF).ru_maxrss recorded separately",
                "pid": os.getpid(), "bytes": memory["VmHWM_bytes"],
                "raw_linux_memory_at_start": self.memory_at_start,
                "raw_linux_memory_at_finish": memory,
                "rusage_caveat": "A bounded control on this host observed ru_maxrss already at13,869,480KiB before Qt import while proc VmHWM was18,220KiB; getrusage remained unchanged across the run. Retain raw getrusage, but use the current process address-space VmHWM when the two disagree. The launcher/high-water cause is not established by that observation.",
                "scope": "Peak resident set of this single Python process containing Qt, in-process ONNX Runtime worker threads, media codecs and test-control code, through workflow and owned-process cleanup before recording validation. Excludes Xvfb, FFmpeg recorder, peer processes and accelerator allocations; no sum across concurrent processes.",
                "elapsed_wall_seconds_separate": self.receipt["elapsed_seconds"],
                "comparison_limits": "Loaded shared-host measurement; not Topaz, native Mac, total-system memory or time to accepted output."}
        self.receipt["source_files_after"] = source_hashes()
        self.receipt["checks"]["application_source_unchanged"] = self.receipt["source_files_after"] == self.receipt["source_files"]
        self.receipt["checks"]["journey_helper_unchanged"] = digest(__file__) == self.receipt["journey_script_sha256"]
        self.receipt["checks"]["original_fixture_unchanged_at_finish"] = digest(self.args.fixture) == self.receipt["input_sha256"]
        self.receipt["checks"]["owned_processes_reaped"] = all(item.get("reaped") and not Path(f"/proc/{item['pid']}").exists()
                                                               for item in self.receipt["processes"].values())
        self.receipt["checks"]["no_partial_exports"] = not list(self.exports.glob(".*.partial-*"))
        if not self.receipt["checks"]["application_source_unchanged"]:
            self.receipt.update(status="failed", error="Application source changed during capture; replay against one fixed source version is required.")
        if self.recorder is not None and self.recording.is_file():
            import av
            with av.open(str(self.recording)) as container:
                stream = container.streams.video[0]
                frames, last = 0, None
                for frame in container.decode(stream):
                    frames += 1
                    last = float(frame.pts * frame.time_base)
            self.receipt["recording"] = {"path": str(self.recording), "sha256": digest(self.recording),
                                         "decoded_frames": frames, "last_frame_seconds": last,
                                         "continuous_x11_capture": True, "audio": "Silent desktop capture",
                                         "visual_review": "Not yet watched. Decode validation plus actual state captures are recorded separately."}
            self.receipt["checks"]["recording_decodes"] = frames > 0
        if self.receipt.get("worker_cleanup_error") or not all(self.receipt["checks"].values()):
            self.receipt["status"] = "failed"
        atomic_json(self.directory / "journey.json", self.receipt)
        print(json.dumps({"status": self.receipt["status"], "directory": str(self.directory), "error": self.receipt.get("error")}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=ROOT.parent / "fixtures/frozen/cgi-face.mp4")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    journey = Journey(args)
    try:
        journey.preflight_runtime()
        journey.start_display()
        journey.run_gui()
    except Exception as exc:
        journey.receipt.update(status="failed", error=str(exc), traceback=traceback.format_exc())
    finally:
        journey.finish()
    return 0 if journey.receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

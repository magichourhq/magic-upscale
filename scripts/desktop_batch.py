#!/usr/bin/env python3
"""Actual three-file neural batch, queued cancel and retry on an owned X11 display.

Uses the application and real checksummed CPU Nomos2 model without replacing
workers or inference. All three frozen inputs retain their original bytes.
Allow a one-off supervisor at most2700seconds; the default2400second workflow
deadline reserves time for worker, recording and display cleanup.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fractions import Fraction
import json
from pathlib import Path
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.desktop_journey import Journey, atomic_json, digest, utc
from scripts.verify_decoded_audio import compare as compare_decoded_audio


NAMES = ["cgi-face.mp4", "compressed-phone.mp4", "synthetic-product-text.mp4"]
SETTINGS = {"scale": 2, "preset": "Preserve Detail", "model": "nomos", "provider": "cpu"}


def video_timeline(path):
    import av
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 2
        pts = [str(frame.pts * Fraction(frame.time_base)) for frame in container.decode(stream)]
        if stream.start_time is None or stream.duration is None:
            raise RuntimeError("A frozen/source export has no canonical track endpoint")
        return {"presentation_times": pts,
                "end": str((stream.start_time + stream.duration) * Fraction(stream.time_base)),
                "sample_aspect_ratio": str(stream.sample_aspect_ratio or Fraction(1, 1))}


class BatchJourney(Journey):
    def __init__(self, args):
        self.lock = json.loads(args.fixture_lock.read_text())
        entries = {Path(item["path"]).name: item for item in self.lock["fixtures"]}
        self.inputs = [(args.fixtures / name).resolve(strict=True) for name in NAMES]
        self.locked = {}
        for path in self.inputs:
            entry = entries[path.name]
            if path.is_symlink() or digest(path) != entry["sha256"]:
                raise RuntimeError("The fixed fixture no longer matches its lock: " + str(path))
            self.locked[str(path)] = entry
        args.fixture = self.inputs[0]
        if args.directory is None:
            args.directory = ROOT.parent / "evidence/desktop-batch" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        super().__init__(args)
        self.deadline = self.started + args.timeout
        self.observed_workers = []
        self.stage = "initial_batch"
        self.receipt.update(
            purpose="Real three-file native batch: cancel one queued row during first actual inference, complete two files, Retry canceled row, complete third file.",
            batch_script_sha256=digest(__file__),
            helper_scripts={"desktop_journey": {"path": str(ROOT / "scripts/desktop_journey.py"), "sha256": digest(ROOT / "scripts/desktop_journey.py")},
                            "decoded_audio": {"path": str(ROOT / "scripts/verify_decoded_audio.py"), "sha256": digest(ROOT / "scripts/verify_decoded_audio.py")}},
            fixture_lock={"path": str(args.fixture_lock), "sha256": digest(args.fixture_lock)},
            fixtures=[{"path": str(path), "sha256": digest(path), "bytes": path.stat().st_size} for path in self.inputs],
            import_method="Actual Import videos button and actual QFileDialog; QtTest types all three quoted absolute paths into its filename field and clicks Open. No direct import_files call, mocked picker or reconstructed queue.",
            workflow_deadline_seconds=args.timeout, supervisor_limit_seconds=2700,
            worker_attempts=[], exports=[], independent_audio=[], checks={})
        self.record("three_fixed_fixture_scope_locked")

    def wait_for(self, label, predicate, timeout=600):
        if "cleanup" not in label:
            timeout = min(timeout, max(0.1, self.deadline - time.monotonic()))
        return super().wait_for(label, predicate, timeout)

    def import_batch(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLineEdit

        def fill_dialog():
            dialog = QApplication.activeModalWidget()
            try:
                if not isinstance(dialog, QFileDialog):
                    raise RuntimeError("Import button did not open the actual file picker")
                edit = dialog.findChild(QLineEdit, "fileNameEdit")
                if edit is None:
                    raise RuntimeError("The actual file picker has no editable filename field")
                text = " ".join('"' + str(path) + '"' for path in self.inputs)
                self.click(edit, "Batch import filename field")
                self.QTest.keyClick(edit, self.Qt.Key.Key_A, self.Qt.KeyboardModifier.ControlModifier)
                self.QTest.keyClicks(edit, text)
                self.record("qt_test_type", control="Batch import filenames", value=text)
                self.QTest.qWait(250)
                self.capture("01-three-file-picker")
                box = dialog.findChild(QDialogButtonBox)
                accept = next((button for button in box.buttons() if box.buttonRole(button) == QDialogButtonBox.ButtonRole.AcceptRole), None)
                if accept is None:
                    raise RuntimeError("The batch file picker has no accept button")
                self.click(accept, "Open all three selected videos")
            except Exception as exc:
                self.pending_error = exc
                if dialog is not None:
                    dialog.reject()

        QTimer.singleShot(500, fill_dialog)
        self.click(self.window.add_button, "Import three fixed videos")
        if len(self.window.jobs) != 3 or {job["source"] for job in self.window.jobs} != {str(path) for path in self.inputs}:
            raise RuntimeError("The actual file picker did not import exactly all three fixed videos")
        if any(job["status"] != "ready" or any(job.get(key) != value for key, value in SETTINGS.items()) for job in self.window.jobs):
            raise RuntimeError("Imported batch rows are not Ready CPU Nomos2 Preserve Detail")
        self.receipt["checks"]["actual_three_file_picker_import"] = True

    def select(self, job, label):
        index = self.window.jobs.index(job)
        item = self.window.list.item(index)
        self.click(self.window.list.viewport(), label, self.window.list.visualItemRect(item).center())
        if self.window.selected()["id"] != job["id"]:
            raise RuntimeError("Native queue click selected the wrong row")

    def observe_worker(self):
        try:
            worker = self.window.worker
            if worker is None or any(worker is observed for observed in self.observed_workers):
                return
            self.observed_workers.append(worker)
            job = next(job for job in self.window.jobs if job["id"] == self.window.active_id)
            attempt = {"stage": self.stage, "job_id": job["id"], "source": job["source"],
                       "destination": str(worker.destination), "started_at_utc": utc(),
                       "settings": {key: job[key] for key in SETTINGS}, "preview": worker.preview}
            self.receipt["worker_attempts"].append(attempt)
            self.watch_worker(self.stage + ":" + job["name"])
            worker.finished_job.connect(lambda result, item=attempt: item.update(terminal=result, ended_at_utc=utc()))
        except Exception as exc:
            self.pending_error = exc

    def verify_export(self, job):
        if job["status"] != "complete":
            raise RuntimeError("A batch file did not complete: " + str(job))
        source, output = Path(job["source"]), Path(job["output"])
        receipt_path = Path(str(output) + ".receipt.json")
        receipt = json.loads(receipt_path.read_text())
        expected_frames = sum(frame.get("media_type") == "video" for frame in self.locked[str(source)]["metadata"]["presentation_frames"])
        if (output.parent != self.exports or output == source or receipt.get("preview_seconds") is not None or
                receipt.get("frames") != expected_frames or receipt["source_sha256"] != self.locked[str(source)]["sha256"] or
                receipt["output_sha256"] != digest(output) or receipt.get("original_unchanged") is not True or
                any(receipt["settings"].get(key) != value for key, value in SETTINGS.items() if key != "model")):
            raise RuntimeError("Actual full batch export bytes/settings/count differ from the frozen input or request")
        model = receipt.get("model", {})
        if (model.get("native_scale") != 2 or model.get("providers") != ["CPUExecutionProvider"] or
                not model.get("id", "").startswith("nomos-") or not model.get("artifacts")):
            raise RuntimeError("Batch export did not identify actual checksummed native2x Nomos CPU inference")
        if not all(receipt["validation"].get(key) is True for key in
                   ("decoded", "timing_preserved", "audio_bitstream_preserved", "color_metadata_matches_resolved_settings")):
            raise RuntimeError("A batch export lacks passed timing/audio/color validation")
        source_timeline, output_timeline = video_timeline(source), video_timeline(output)
        if source_timeline != output_timeline:
            raise RuntimeError("Independent decoded video PTS/end/SAR differ after the full batch export")
        audio = compare_decoded_audio(source, output)
        if not audio["passed"]:
            raise RuntimeError("Independent decoded PCM/layout/sample-count/timestamp validation failed")
        self.receipt["independent_audio"].append({"source": str(source), "output": str(output), **audio})
        item = {"source": str(source), "path": str(output), "sha256": digest(output),
                "receipt_path": str(receipt_path), "receipt_sha256": digest(receipt_path),
                "frames": expected_frames, "settings": receipt["settings"], "model": model,
                "validation": receipt["validation"], "independent_video_timeline": output_timeline}
        self.receipt["exports"].append(item)
        self.record("real_full_batch_export_verified", source=str(source), output=str(output), frames=expected_frames)
        return item

    def run_steps(self):
        from PySide6.QtCore import QTimer
        window = self.window
        if window.jobs or window.current_settings() != SETTINGS:
            raise RuntimeError("The batch journey did not start with a clean queue and required default settings")
        self.capture("00-clean-app")
        self.import_batch()
        self.capture("02-three-ready-files")
        self.choose_export_folder()
        self.observer = QTimer(window)
        self.observer.timeout.connect(self.observe_worker)
        self.observer.start(100)
        self.click(window.start_button, "Upscale actual three-file batch")
        self.observe_worker()
        first_worker, first_id = window.worker, window.active_id
        self.wait_for("first real batch inference progress", lambda: self.active_progress.get("frames", 0) >= 2, self.args.timeout)
        pending = next((job for job in reversed(window.jobs) if job["status"] == "queued"), None)
        if pending is None or pending["id"] == first_id:
            raise RuntimeError("No separately queued row exists during the first actual inference")
        self.select(pending, "Select one queued row while first worker continues")
        self.capture("03-first-active-and-two-queued")
        self.click(window.cancel_button, "Cancel selected queued file")
        if pending["status"] != "cancelled" or window.worker is not first_worker or window.active_id != first_id or first_worker.cancel_event.is_set():
            raise RuntimeError("Queued cancellation affected the active file or failed to cancel only the selected row")
        if window.status.text().startswith("Queued."):
            raise RuntimeError("Cancelled row retained stale Queued guidance")
        self.receipt["cancelled_row"] = {"job_id": pending["id"], "source": pending["source"], "status": pending["status"],
                                         "status_caption": window.status.text(),
                                         "during_active_job_id": first_id,
                                         "during_active_source": next(job["source"] for job in window.jobs if job["id"] == first_id)}
        self.capture("04-one-queued-cancelled-active-continues")
        self.wait_for("two actual full batch exports", lambda: window.worker is None and not window.batch_running, self.args.timeout)
        complete = [job for job in window.jobs if job["status"] == "complete"]
        if len(complete) != 2 or pending["status"] != "cancelled" or len(self.receipt["worker_attempts"]) != 2:
            raise RuntimeError("Initial batch did not export exactly the two uncancelled rows")
        if any(item["source"] == pending["source"] for item in self.receipt["worker_attempts"]):
            raise RuntimeError("The canceled queued file launched inference before Retry")
        unchanged = {job["output"]: digest(job["output"]) for job in complete}
        for job in complete:
            self.verify_export(job)
        if list(self.exports.glob(Path(pending["source"]).stem + "-magic-*.mp4")):
            raise RuntimeError("The canceled queued row unexpectedly created a final output")
        self.capture("05-two-full-exports-one-cancelled")
        self.select(pending, "Select cancelled row for Retry")
        self.click(window.retry_button, "Retry cancelled queued file")
        if pending["status"] != "ready":
            raise RuntimeError("Actual Retry did not restore the canceled row to Ready")
        self.stage = "retry_cancelled"
        self.capture("06-cancelled-row-ready-to-retry")
        self.click(window.start_button, "Upscale batch to run only the retried file")
        self.observe_worker()
        if window.active_id != pending["id"]:
            raise RuntimeError("Retry batch reran a completed file instead of the canceled row")
        self.wait_for("retried actual full export", lambda: window.worker is None and not window.batch_running, self.args.timeout)
        self.verify_export(pending)
        if len(self.receipt["worker_attempts"]) != 3 or len({item["source"] for item in self.receipt["worker_attempts"]}) != 3:
            raise RuntimeError("Actual worker history does not contain exactly one full attempt per fixed file")
        if (len({item["destination"] for item in self.receipt["worker_attempts"]}) != 3 or
                any(item.get("terminal", {}).get("status") != "complete" or item["preview"] for item in self.receipt["worker_attempts"])):
            raise RuntimeError("Batch worker terminals/destinations do not prove three distinct actual full exports")
        if any(digest(Path(path)) != checksum for path, checksum in unchanged.items()):
            raise RuntimeError("Retry changed a previously completed output")
        if any(job["status"] != "complete" for job in window.jobs):
            raise RuntimeError("Not all three files finished with per-file Complete status")
        persisted = json.loads((window.data / "queue.json").read_text())
        if {item["id"]: (item["status"], item.get("output")) for item in persisted} != {item["id"]: (item["status"], item["output"]) for item in window.jobs}:
            raise RuntimeError("Actual saved queue does not retain all three completed outputs")
        self.receipt["final_queue"] = [{key: job.get(key) for key in ("id", "source", "status", "output", "scale", "preset", "model", "provider")} for job in window.jobs]
        self.capture("07-three-complete-after-real-retry")
        for index, job in enumerate(window.jobs):
            self.select(job, "Review completed " + job["name"])
            self.wait_verified_comparison(job, "output", timeout=30)
            if "Review the verified export" not in window.status.text():
                raise RuntimeError("Completed row did not show export-review guidance")
            self.capture(f"08-completed-{index + 1}-{Path(job['source']).stem}")
        self.receipt["checks"].update(real_multi_file_neural_batch=True, queued_cancel_during_first_actual_worker=True,
                                       canceled_row_not_run_before_retry=True, two_other_full_exports=True,
                                       actual_retry_full_export=True, three_independent_pcm_timing_checks=True,
                                       completed_outputs_not_reprocessed_or_overwritten=True, final_per_file_status_persisted=True,
                                       selected_status_guidance_matches_cancel_and_complete=True)

    def drive(self):
        try:
            self.run_steps()
            self.receipt["status"] = "passed"
        except Exception as exc:
            self.receipt.update(status="failed", error=str(exc), traceback=traceback.format_exc())
            self.record("batch_journey_failed", error=str(exc))
            try:
                self.capture("failure-desktop")
            except Exception:
                pass
        finally:
            self.window.batch_running = False
            if hasattr(self, "observer"):
                self.observer.stop()
            if self.window.worker is not None:
                self.window.worker.cancel_event.set()
                try:
                    self.wait_for("owned worker cleanup", lambda: self.window.worker is None, timeout=120)
                except Exception as exc:
                    self.receipt.update(status="failed", worker_cleanup_error=str(exc))
            if self.window.worker is None:
                self.window.close()
            self.app.quit()

    def finish(self):
        super().finish()
        self.receipt["checks"]["all_frozen_originals_unchanged"] = all(digest(path) == self.locked[str(path)]["sha256"] for path in self.inputs)
        self.receipt["checks"]["fixture_lock_unchanged"] = digest(self.args.fixture_lock) == self.receipt["fixture_lock"]["sha256"]
        self.receipt["checks"]["helper_sources_unchanged"] = all(digest(item["path"]) == item["sha256"] for item in self.receipt["helper_scripts"].values())
        self.receipt["checks"]["batch_script_unchanged"] = digest(__file__) == self.receipt["batch_script_sha256"]
        self.receipt["checks"]["no_partial_outputs"] = not list(self.exports.glob(".*.partial-*"))
        self.receipt["checks"]["owned_processes_reaped"] = all(item.get("reaped") and not Path(f"/proc/{item['pid']}").exists() for item in self.receipt["processes"].values())
        if not all(self.receipt["checks"].values()) or self.receipt.get("worker_cleanup_error"):
            self.receipt["status"] = "failed"
        self.receipt["visual_review"] = "Pending direct native PNG/recording inspection. Producer checks do not alone prove the painted desktop state."
        atomic_json(self.directory / "journey.json", self.receipt)
        atomic_json(self.directory / "batch.json", self.receipt)
        print(json.dumps({"status": self.receipt["status"], "batch_receipt": str(self.directory / "batch.json"),
                          "sha256": digest(self.directory / "batch.json"), "error": self.receipt.get("error")}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=ROOT.parent / "fixtures/frozen")
    parser.add_argument("--fixture-lock", type=Path, default=ROOT.parent / "fixtures/fixture-lock.json")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--timeout", type=int, default=2400, help="Workflow deadline in seconds, maximum2400; supervisor maximum2700")
    args = parser.parse_args()
    if not 60 <= args.timeout <= 2400:
        parser.error("--timeout must be between60 and2400seconds to reserve cleanup within45minutes")
    args.fixtures, args.fixture_lock = args.fixtures.resolve(strict=True), args.fixture_lock.resolve(strict=True)
    journey = BatchJourney(args)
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

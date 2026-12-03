#!/usr/bin/env python3
"""Actual Xvfb/Qt state proof reopening prior verified outputs; no inference.

The persisted queue is an explicitly reconstructed test fixture, not a claim
that this fresh profile performed the prior full neural workflow. Original
journey artifacts and media remain read-only. Real Qt controls exercise the
painted settings, selection/removal and empty-state regressions.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.desktop_journey import Journey, atomic_json, digest, source_hashes, utc


class StateProof(Journey):
    def __init__(self, args):
        self.producer = json.loads(args.producer.read_text())
        args.fixture = Path(self.producer["fixture"])
        if args.directory is None:
            args.directory = ROOT.parent / "evidence/desktop-state-proof" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        super().__init__(args)
        self.receipt.update(
            purpose="Bounded state-only proof using reconstructed persisted queue and existing verified real outputs.",
            state_proof_script_sha256=digest(__file__),
            helper_script={"path": str(ROOT / "scripts/desktop_journey.py"), "sha256": digest(ROOT / "scripts/desktop_journey.py")},
            import_method="Disclosed setup: write a reconstructed queue.json before MainWindow starts; then select/change/cancel/remove through actual QtTest controls.",
            environment={"os": sys.platform, "implementation": "Actual source Qt app on fresh owned Xvfb/profile; local real media decode only.",
                         "inference": "No new inference. No Worker is launched by this proof; no model stub or replacement is installed.",
                         "network_isolation": "Not asserted; separate offline-install proof applies.", "native_macos": "untested", "topaz": "untested", "audible_playback": "unverified"},
            progress_scope="Fresh reopened profile has no prior completion progress; its actual native QProgressBar value is captured (Qt reset/blank is-1). Final explicit0% is verified. No100% to0% transition is claimed; a separate unit regression covers nonzero reset.",
        )
        self.protected = {str(path): digest(path) for path in sorted(args.producer.parent.iterdir()) if path.is_file()}
        self.validated_media = {}
        self.background_verification_events = []
        self.record("state_only_scope_disclosed")

    def verified_pair(self, role):
        item = self.producer[role]
        path = Path(item["path"])
        receipt_path = Path(str(path) + ".receipt.json")
        receipt = json.loads(receipt_path.read_text())
        if (digest(path) != item["sha256"] or digest(path) != receipt["output_sha256"] or
                receipt["source"] != str(self.args.fixture) or digest(self.args.fixture) != receipt["source_sha256"] or
                not all(receipt["validation"].get(key) for key in ("decoded", "timing_preserved", "audio_bitstream_preserved"))):
            raise RuntimeError(f"{role} bytes/receipt do not match the successful original journey.")
        if (role == "export") != (receipt.get("preview_seconds") is None):
            raise RuntimeError(f"Wrong full/prefix receipt for {role}.")
        for protected in (path, receipt_path, self.args.fixture):
            self.protected[str(protected)] = digest(protected)
        result = {"path": str(path), "sha256": digest(path), "receipt_path": str(receipt_path),
                  "receipt_sha256": digest(receipt_path), "receipt": receipt}
        self.validated_media[role] = result
        return result

    def prepare_queue(self):
        from PySide6.QtCore import QStandardPaths
        from magic_upscale.app import artifact_metadata, inspect_source

        if self.producer["status"] != "passed":
            raise RuntimeError("The producer full journey did not pass.")
        completed, preview = self.verified_pair("export"), self.verified_pair("preview")
        if not completed["receipt"]["model"]["id"].startswith("nomos-"):
            raise RuntimeError("This bounded fixture expects the verified Nomos CGI export.")
        phone = self.args.phone.resolve(strict=True)
        self.protected[str(phone)] = digest(phone)
        shared = {"preset": "Preserve Detail", "provider": "cpu", "model": "nomos", "error": ""}
        source_info, source_identity = inspect_source(self.args.fixture)
        phone_info, phone_identity = inspect_source(phone)
        output_meta = artifact_metadata(Path(completed["path"]), completed["receipt"], threading.Event())
        preview_meta = artifact_metadata(Path(preview["path"]), preview["receipt"], threading.Event())
        if output_meta["source_sha256"] != digest(self.args.fixture) or preview_meta["source_sha256"] != digest(self.args.fixture):
            raise RuntimeError("Prior neural artifacts were produced from different source bytes")
        jobs = [
            {"id": "state-proof-completed-cgi", "source": str(self.args.fixture), "name": self.args.fixture.name,
             "info": source_info, "source_identity": source_identity,
             "source_sha256": output_meta["source_sha256"], "status": "complete", "scale": 2,
             "output": completed["path"], "preview": preview["path"],
             "output_meta": output_meta, "preview_meta": preview_meta, **shared},
            {"id": "state-proof-ready-phone", "source": str(phone), "name": phone.name,
             "info": phone_info, "source_identity": phone_identity, "status": "ready", "scale": 4, **shared},
        ]
        fixture = self.directory / "persisted-queue-fixture.json"
        with fixture.open("x") as handle:
            json.dump(jobs, handle, indent=2)
            handle.write("\n")
        profile_queue = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)) / "queue.json"
        profile_queue.parent.mkdir(parents=True, exist_ok=True)
        with profile_queue.open("x") as handle:
            json.dump(jobs, handle, indent=2)
            handle.write("\n")
        self.receipt["setup_provenance"] = {
            "method": "Constructed before MainWindow from actual media and verified receipts. Queue IDs/statuses/settings are test setup; they are not an original saved queue or a new inference completion.",
            "producer_journey": str(self.args.producer), "producer_journey_sha256": digest(self.args.producer),
            "media": self.validated_media, "phone": {"path": str(phone), "sha256": digest(phone)},
            "fixture": str(fixture), "fixture_sha256": digest(fixture), "profile_queue": str(profile_queue),
            "initial_queue": jobs,
            "identity_attestation": "Current source identities from actual inspect_source; exact source SHA matches both prior real neural receipts; output and sidecar identities/SHA read by actual artifact_metadata. No validation receipt is invented or rewritten. The real asynchronous SourceVerifier still gates comparison in MainWindow.",
            "complete_row_rendering": "The actual app opens the final export for a Complete row. The prior preview is checked and stored in the fixture, but the full export is the initial rendered result.",
        }
        self.record("disclosed_persisted_queue_fixture_written", profile_queue=str(profile_queue))

    def require(self, key, condition, detail):
        self.receipt["checks"][key] = bool(condition)
        if not condition:
            raise RuntimeError(detail)

    def observe_source_verifier(self, *_):
        # Connected after MainWindow's actual row-change handler. This observes
        # the real thread before the nested Qt event loop delivers its signal.
        verifier = self.window.source_verifier
        if verifier is None:
            return
        self.receipt.setdefault("background_verifiers", []).append({"class": type(verifier).__name__, "request": verifier.request})
        verifier.verified.connect(lambda event: self.background_verification_events.append(dict(event)))
        self.receipt["background_verification_events"] = self.background_verification_events

    def state(self):
        window, compare = self.window, self.window.compare
        self.require("no_new_inference_worker", window.worker is None, "Unexpected inference Worker; this proof must only reopen existing media.")
        return {
            "jobs": [{key: job.get(key) for key in ("id", "name", "source", "status", "scale", "preview", "output")} for job in window.jobs],
            "selected_row": window.list.currentRow(), "title": window.file_title.text(), "count": window.count.text(),
            "scale_selector": window.scale.currentText(), "status": window.status.text(), "progress_value": window.progress.value(),
            "original_reader": compare.original is not None, "result_reader": compare.result is not None,
            "original_path": str(compare.original_path),
            "result_container": str(compare.result.container.name) if compare.result else None,
            "left_rgb_shape": list(compare.left.rgb.shape) if compare.left.rgb is not None else None,
            "right_rgb_shape": list(compare.right.rgb.shape) if compare.right.rgb is not None else None,
            "left_placeholder": compare.left.text(), "right_placeholder": compare.right.text(),
            "timeline_position": compare.position, "timeline_limit": compare.limit,
            "timeline_label": compare.time_label.text(), "slider_minimum": compare.slider.minimum(), "slider_maximum": compare.slider.maximum(),
            "audio_source_empty": compare.player.source().isEmpty(), "worker": None,
            "active_popup": type(self.app.activePopupWidget()).__name__ if self.app.activePopupWidget() else None,
            "comparison_verifier_active": bool(window.source_verifier or window._pending_source_verification),
            "displayed_artifact": window._displayed_artifact,
        }

    def capture(self, name):
        # Explicit repaint opportunity, unlike the raced producer screenshot.
        self.app.processEvents()
        self.QTest.qWait(200)
        self.app.processEvents()
        path = self.directory / f"{name}.png"
        if path.exists():
            raise RuntimeError(f"Refusing to overwrite capture: {path}")
        if not self.app.primaryScreen().grabWindow(0).save(str(path)):
            raise RuntimeError(f"Cannot capture actual X11 screen: {path}")
        self.receipt["captures"].append({"path": str(path), "sha256": digest(path), "at_utc": utc(),
                                         "elapsed_seconds": round(time.monotonic() - self.started, 3),
                                         "method": "Actual native1440x1000 QScreen X11 desktop; processEvents+200ms Qt paint wait. No resizing, compositing, redraw or image edits.",
                                         "state": self.state()})
        self.record("painted_desktop_captured", path=str(path))

    def run_steps(self):
        from PySide6.QtWidgets import QPushButton

        window = self.window
        self.require("persisted_queue_restored", len(window.jobs) == 2, "Fresh app did not restore the disclosed two-file queue.")
        item = window.list.item(0)
        self.click(window.list.viewport(), "Select reopened completed CGI", window.list.visualItemRect(item).center())
        self.wait_verified_comparison(window.selected(), "output", timeout=15)
        self.require("actual_background_verifier_approved_prior_result", any(event.get("ok") is True
                     and event.get("job_id") == window.selected()["id"] for event in self.background_verification_events),
                     "No successful actual asynchronous SourceVerifier event was observed for the reopened result.")
        self.require("actual_complete_output_reopened", window.selected()["status"] == "complete" and window.compare.result is not None
                     and str(window.compare.result.container.name) == self.validated_media["export"]["path"]
                     and window.compare.right.rgb is not None and window.compare.right.rgb.shape[:2] == (288, 512),
                     "Actual final CGI export was not reopened/decoded by the app.")
        self.capture("00-reopened-complete-cgi")

        self.click(window.scale, "Output scale selector")
        popup = window.scale.view()
        # Route keyboard events to the actual popup view. Sending them to the
        # underlying combo can change its index while leaving the popup open.
        self.record("qt_test_key", control="Actual scale popup view", keys=["End", "Return"])
        self.QTest.keyClick(popup, self.Qt.Key.Key_End)
        self.QTest.keyClick(popup, self.Qt.Key.Key_Return)
        self.app.processEvents()
        self.QTest.qWait(200)
        self.require("scale_popup_committed_and_closed", not popup.isVisible() and self.app.activePopupWidget() is None,
                     "Actual scale-option click did not commit/close its popup.")
        self.require("changed_settings_clear_result", window.selected()["status"] == "ready" and window.selected()["scale"] == 4
                     and "preview" not in window.selected() and window.compare.result is None and window.compare.right.rgb is None
                     and window.compare.right.text() == "Generate a preview to compare" and window.compare.left.rgb is not None,
                     "Changed4x settings did not clear the previous result and mark the file Ready.")
        self.capture("01-settings-4x-clears-preview")

        self.click(window.cancel_button, "Cancel ready CGI after settings change")
        self.require("ready_cgi_cancelled", window.selected()["status"] == "cancelled", "Ready CGI was not canceled.")
        remove = next(button for button in window.findChildren(QPushButton) if button.text() == "Remove finished files")
        self.click(remove, "Remove canceled CGI, retain phone")
        self.require("removal_selects_phone", len(window.jobs) == 1 and window.selected()["source"] == str(self.args.phone.resolve())
                     and window.file_title.text() == self.args.phone.name and window.compare.original_path == self.args.phone.resolve()
                     and window.compare.left.rgb is not None and window.compare.left.rgb.shape[:2] == (384, 216)
                     and window.compare.result is None and window.compare.right.rgb is None,
                     "Removal did not select/render the actual remaining phone clip.")
        self.capture("02-removal-selects-phone")

        self.click(window.cancel_button, "Cancel final ready phone")
        self.click(remove, "Remove final canceled phone")
        compare = window.compare
        self.require("empty_queue_clears_images", not window.jobs and compare.original is None and compare.result is None
                     and compare.left.rgb is None and compare.right.rgb is None and compare.player.source().isEmpty(),
                     "Empty queue retained a video reader, frame or audio source.")
        self.require("empty_metadata_resets", compare.position == compare.limit == 0 and compare.slider.minimum() == compare.slider.maximum() == 0
                     and compare.time_label.text() == "0.00s / 0.00s" and window.progress.value() == 0 and window.count.text() == "0 files"
                     and window.file_title.text() == "Your video, restored locally" and window.status.text() == "Ready. Your videos stay on this device.",
                     "Empty queue retained stale timeline/progress/title/status metadata.")
        self.capture("03-empty-queue-reset")
        self.record("state_only_controls_verified", no_new_inference=True)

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
        self.prepare_queue()
        self.window = MainWindow()
        self.window.list.currentRowChanged.connect(self.observe_source_verifier)
        self.observe_source_verifier()
        self.window.move(70, 70)
        self.window.show()
        self.start_recording()

        def timeout():
            self.receipt.update(status="failed", error="Bounded state proof exceeded30seconds.")
            self.window.close()
            self.app.quit()

        QTimer.singleShot(30000, timeout)
        QTimer.singleShot(1000, self.drive)
        self.app.exec()

    def finish(self):
        if self.window is not None and not self.window._closing:
            self.window.close()
        super().finish()
        self.receipt["checks"]["original_evidence_and_media_unchanged"] = all(Path(path).is_file() and digest(path) == value for path, value in self.protected.items())
        self.receipt["protected_before_sha256"] = self.protected
        self.receipt["checks"]["helper_source_unchanged"] = digest(ROOT / "scripts/desktop_journey.py") == self.receipt["helper_script"]["sha256"]
        for process in self.receipt["processes"].values():
            process["proc_absent_after_reap"] = not Path(f"/proc/{process['pid']}").exists()
        self.receipt["checks"]["owned_processes_reaped"] = all(item.get("reaped") and item.get("proc_absent_after_reap") for item in self.receipt["processes"].values())
        self.receipt["checks"]["comparison_verifier_reaped"] = bool(self.window is not None and self.window.source_verifier is None
                                                                  and self.window._pending_source_verification is None)
        if not all(self.receipt["checks"].values()):
            self.receipt.update(status="failed", error="One or more final proof/unchanged/cleanup checks failed.")
        self.receipt["visual_review"] = "Pending direct screenshot inspection; app-state assertions and capture success do not alone establish the painted view."
        atomic_json(self.directory / "journey.json", self.receipt)
        atomic_json(self.directory / "state-proof.json", self.receipt)
        print(json.dumps({"status": self.receipt["status"], "state_proof": str(self.directory / "state-proof.json"),
                          "sha256": digest(self.directory / "state-proof.json"), "new_inference": False}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--producer", type=Path, default=ROOT.parent / "evidence/desktop-journey/20261202T094354Z/journey.json")
    parser.add_argument("--phone", type=Path, default=ROOT.parent / "fixtures/frozen/compressed-phone.mp4")
    parser.add_argument("--directory", type=Path)
    args = parser.parse_args()
    args.producer, args.phone = args.producer.resolve(strict=True), args.phone.resolve(strict=True)
    proof = StateProof(args)
    try:
        proof.preflight_runtime()
        proof.start_display()
        proof.run_gui()
    except Exception as exc:
        proof.receipt.update(status="failed", error=str(exc), traceback=traceback.format_exc())
    finally:
        proof.finish()
    return 0 if proof.receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

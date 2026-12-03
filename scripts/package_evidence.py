#!/usr/bin/env python3
"""Package final, verified local evaluation evidence. No network or runtime edits."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT.parent


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def load(path):
    return json.loads(local_file(path).read_text())


def local_file(path):
    raw = Path(path).absolute()
    if raw.is_symlink():
        raise ValueError("Evidence must not be a symlink: " + str(raw))
    resolved = raw.resolve(strict=True)
    if not resolved.is_relative_to(BASE) or not resolved.is_file():
        raise ValueError("Evidence must be a regular local task file: " + str(resolved))
    return resolved


class Evidence:
    def __init__(self):
        self.files = {}

    def add(self, path):
        path = local_file(path)
        self.files[path.relative_to(BASE).as_posix()] = path
        return path

    def checked(self, path, checksum):
        path = self.add(path)
        if not checksum or digest(path) != checksum:
            raise ValueError("Evidence checksum changed: " + str(path))
        return path

    def tree(self, directory):
        directory = Path(directory).resolve(strict=True)
        if not directory.is_relative_to(BASE) or not directory.is_dir():
            raise ValueError("Evidence directory is outside the task: " + str(directory))
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError("Evidence tree contains a symlink: " + str(path))
            if path.is_file() and not path.name.endswith(".tmp"):
                self.add(path)

    def media(self, item):
        path = self.checked(item["path"], item["sha256"])
        self.add(Path(str(path) + ".receipt.json"))


def verify_captures(receipt, evidence):
    captures = receipt.get("captures", [])
    if not captures:
        raise ValueError("A desktop proof needs actual captured states")
    for capture in captures:
        evidence.checked(capture["path"], capture["sha256"])
    recording = receipt.get("recording", {})
    evidence.checked(recording["path"], recording["sha256"])
    if recording.get("continuous_x11_capture") is not True or recording.get("decoded_frames", 0) <= 0:
        raise ValueError("Desktop recording must be a decoded actual X11 capture")


def verify_source_snapshot(path, evidence):
    snapshot = load(path)
    files = snapshot.get("files", [])
    if not files:
        raise ValueError("Current source snapshot must list source files and hashes")
    entries = files.items() if isinstance(files, dict) else [(item["path"], item["sha256"]) for item in files]
    for filename, checksum in entries:
        source = Path(filename)
        source = local_file(source if source.is_absolute() else ROOT / source)
        if not source.is_relative_to(ROOT) or digest(source) != checksum:
            raise ValueError("Source snapshot no longer describes current source: " + str(source))
    evidence.add(path)
    return snapshot


def verify_junit(path, evidence):
    root = ET.parse(local_file(path)).getroot()
    cases = list(root.iter("testcase"))
    if not cases or any(case.find("failure") is not None or case.find("error") is not None for case in cases):
        raise ValueError("Final regression JUnit must contain tests and no failure/error: " + str(path))
    evidence.add(path)
    return {"path": str(Path(path).resolve()), "sha256": digest(Path(path)),
            "tests": len(cases), "skipped": sum(case.find("skipped") is not None for case in cases),
            "failures": 0, "errors": 0}


def verify_state_proof(path, evidence):
    path = Path(path)
    path = path / "state-proof.json" if path.is_dir() else path
    proof = load(path)
    if proof.get("status") != "passed":
        raise ValueError("Explicit --state-proof must identify a passed supplementary desktop-state proof")
    candidates = []
    for candidate in (BASE / "evidence").glob("desktop-state-proof*/**/state-proof.json"):
        item = load(candidate)
        if item.get("status") == "passed":
            candidates.append((item.get("started_at_utc", ""), candidate.resolve()))
    if candidates and path.resolve() != max(candidates)[1]:
        raise ValueError("--state-proof must select the latest passed supplementary proof explicitly")
    for key in ("application_source_unchanged", "recording_decodes", "owned_processes_reaped",
                "original_evidence_and_media_unchanged"):
        if proof.get("checks", {}).get(key) is not True:
            raise ValueError("Supplementary state proof lacks check: " + key)
    review_path = path.parent / "visual-review.json"
    review = load(review_path)
    reviewed_from_proof = proof.get("visual_review", {})
    reviewed_from_proof = reviewed_from_proof if isinstance(reviewed_from_proof, dict) else {}
    # Either direction can bind a separate review without introducing a
    # circular review-SHA ↔ producer-SHA dependency.
    direct_binding = review.get("state_proof_sha256") == digest(path)
    producer_binding = (reviewed_from_proof.get("review_sha256") == digest(review_path)
                        and reviewed_from_proof.get("review") == str(review_path.resolve()))
    static_review = review.get("status") == "passed_for_four_static_screenshot_claims"
    if static_review:
        inspected = {item.get("path"): item.get("sha256") for item in review.get("images", [])
                     if item.get("directly_inspected_native_png") is True and item.get("passed") is True}
        static_review = all(inspected.get(item["path"]) == item["sha256"] for item in proof.get("captures", []))
    if not ((review.get("verdict") == "passed" or static_review) and (direct_binding or producer_binding)):
        raise ValueError("A passed direct visual review of the exact state proof is required")
    verify_captures(proof, evidence)
    setup = proof.get("setup_provenance", {})
    if not setup.get("method") or not setup.get("producer_journey"):
        raise ValueError("State-only setup must disclose its reconstructed queue and original producer")
    evidence.checked(setup["producer_journey"], setup["producer_journey_sha256"])
    for item in setup.get("media", {}).values():
        evidence.checked(item["path"], item["sha256"])
        evidence.checked(item["receipt_path"], item["receipt_sha256"])
    if setup.get("fixture"):
        evidence.checked(setup["fixture"], setup["fixture_sha256"])
    evidence.tree(path.parent)
    if proof.get("state_proof_script_sha256"):
        evidence.checked(ROOT / "scripts/desktop_state_proof.py", proof["state_proof_script_sha256"])
    helper = proof.get("helper_script")
    if helper:
        evidence.checked(helper["path"], helper["sha256"])
    return path, proof, review


def verify_journey(directory, evidence):
    directory = Path(directory)
    producer_path = directory / "journey.json"
    producer = load(producer_path)
    if producer.get("status") != "passed":
        raise ValueError("A passed real desktop producer journey is required")
    reconciled_path = directory / "journey-reconciled.json"
    reconciliation_path = directory / "capture-reconciliation.json"
    reconciled = load(reconciled_path)
    reconciliation = load(reconciliation_path)
    if reconciled.get("status") != "passed" or reconciliation.get("all_capture_hashes_verified") is not True:
        raise ValueError("A passed, independently reconciled capture map is required")
    if reconciliation.get("original_producer_receipt_sha256") != digest(producer_path):
        raise ValueError("The original producer journey was changed after reconciliation")
    if reconciled.get("capture_reconciliation") != reconciliation:
        raise ValueError("Derived journey and separate capture reconciliation disagree")
    for change in reconciliation.get("changes", []):
        if change["expected_sha256"] != change["preserved_sha256"]:
            raise ValueError("Capture reconciliation substituted different image bytes")
        evidence.checked(change["preserved_path"], change["expected_sha256"])
    verify_captures(reconciled, evidence)
    captured_script = directory / "captured-journey-script.py"
    evidence.checked(captured_script, producer["journey_script_sha256"])
    for key in ("preview", "export"):
        if producer.get(key):
            evidence.media(producer[key])
    audit_path = directory / "supplementary-visual-audit/visual-review.json"
    audit = load(audit_path)
    # Preserve the producer's in-memory assertions, the path repair and the
    # independent visual gap. A later state proof supplements, never rewrites it.
    if not audit.get("requested_repaint_evidence") or not audit.get("limitations"):
        raise ValueError("The original journey's disclosed visual-review gap must be retained")
    evidence.tree(directory)
    return producer_path, reconciled_path, reconciliation_path, audit_path


def verify_current_journey(directory, evidence):
    directory = Path(directory).resolve(strict=True)
    path = directory / "journey.json"
    journey = load(path)
    checks = journey.get("checks", {})
    required = ("real_preview", "synchronized_playback", "native_pixel_dialog", "active_cancel",
                "retry", "final_export", "original_unchanged", "application_source_unchanged",
                "recording_decodes")
    if (journey.get("status") != "passed" or not checks or not all(checks.values())
            or not all(checks.get(key) is True for key in required)):
        raise ValueError("The current-source full desktop journey must pass preview, playback, crop, cancel, retry and export")
    expected = {p.relative_to(ROOT).as_posix() for p in (ROOT / "magic_upscale").glob("*.py")}
    if set(journey.get("source_files", {})) != expected:
        raise ValueError("The current journey must identify every current application module")
    for filename, checksum in journey["source_files"].items():
        evidence.checked(ROOT / filename, checksum)
    evidence.checked(ROOT / "scripts/desktop_journey.py", journey["journey_script_sha256"])
    review = load(directory / "visual-review.json")
    if (review.get("journey_flow_verdict") != "passed"
            or review.get("producer", {}).get("journey_sha256") != digest(path)):
        raise ValueError("The exact current journey needs a separate direct native visual review")
    inspected = {item.get("path"): item.get("sha256") for item in review.get("images", [])
                 if item.get("directly_inspected_native_png") is True and item.get("passed") is True}
    if not all(inspected.get(item["path"]) == item["sha256"] for item in journey.get("captures", [])):
        raise ValueError("Every current journey capture needs a direct review of its exact bytes")
    for key in ("preview", "export"):
        evidence.media(journey[key])
    verify_captures(journey, evidence)
    processes = journey.get("processes", {})
    if not processes or not all(item.get("reaped") is True for item in processes.values()):
        raise ValueError("The current journey must reap its owned display and recorder")
    evidence.tree(directory)
    return path


def verify_offline(path, evidence):
    path = local_file(path)
    host = load(path)
    if host.get("status") != "passed" or host.get("namespace_exit_code") != 0 or host.get("temporary_install_and_profile_removed") is not True:
        raise ValueError("A complete passed clean offline-install host receipt is required")
    child_path = path.parent / "artifacts/offline-install-receipt.json"
    child = load(child_path)
    if child.get("status") != "passed" or child.get("app_ip_network_calls") != 0:
        raise ValueError("The isolated child must pass with zero application IPv4/IPv6 calls")
    for command in child.get("commands", []):
        if command.get("exit_code") != 0 or command.get("ip_network_calls") or not command.get("observed_trace_pids"):
            raise ValueError("An offline application command failed or lacks complete network/process trace evidence")
        evidence.checked(path.parent / "artifacts" / command["trace"], command["trace_sha256"])
    if len(child.get("commands", [])) != 8 or len(set(child.get("executed_model_ids", []))) != 3:
        raise ValueError("Complete offline proof needs all three model graphs and all eight commands")
    display = child.get("x11_test_control", {})
    if (display.get("status") != "passed" or display.get("reaped") is not True or
            not display.get("bundled_xcb_plugin") or not display.get("bundled_cursor_libraries")):
        raise ValueError("The final offline proof must include a passed owned X11/XCB/cursor launch")
    names = {item["name"] for item in host.get("fixtures", [])}
    if names != {"compressed-phone.mp4", "cgi-face.mp4", "synthetic-product-text.mp4"}:
        raise ValueError("The offline proof must execute all three fixed fixtures")
    for item in child.get("exports", []):
        output = path.parent / "artifacts/exports" / item["output"]
        evidence.checked(output, item["sha256"])
        output_receipt = Path(str(output) + ".receipt.json")
        actual = load(output_receipt)
        if actual.get("output_sha256") != item["sha256"] or actual.get("source_sha256") != item["source_sha256"]:
            raise ValueError("Offline export receipt no longer identifies its verified media")
        evidence.add(output_receipt)
    if len(child.get("exports", [])) != 6:
        raise ValueError("The offline proof must retain three full exports, a preview and two native4x smokes")
    screenshot = child["screenshot"]
    evidence.checked(path.parent / "artifacts" / screenshot["path"], screenshot["sha256"])
    evidence.tree(path.parent)
    evidence.checked(ROOT / "scripts/offline_install_test.py", host["script_sha256"])
    return child_path, child


def verify_batch(directory, evidence):
    directory = Path(directory).resolve(strict=True)
    path = directory / "batch.json"
    batch = load(path)
    checks = batch.get("checks", {})
    required = ("real_multi_file_neural_batch", "queued_cancel_during_first_actual_worker",
                "canceled_row_not_run_before_retry", "actual_retry_full_export",
                "three_independent_pcm_timing_checks", "completed_outputs_not_reprocessed_or_overwritten",
                "selected_status_guidance_matches_cancel_and_complete", "final_per_file_status_persisted",
                "all_frozen_originals_unchanged", "owned_processes_reaped", "no_partial_outputs")
    if batch.get("status") != "passed" or not checks or not all(checks.values()) or not all(checks.get(key) is True for key in required):
        raise ValueError("The final real three-file desktop batch must pass cancel/retry, media and status-guidance checks")
    for filename, checksum in batch.get("source_files", {}).items():
        evidence.checked(ROOT / filename, checksum)
    if set(batch.get("source_files", {})) != {p.relative_to(ROOT).as_posix() for p in (ROOT / "magic_upscale").glob("*.py")}:
        raise ValueError("The batch must identify every current application module")
    review = load(directory / "visual-review.json")
    if review.get("batch_flow_verdict") != "passed" or review.get("producer", {}).get("batch_sha256") != digest(path):
        raise ValueError("The exact final batch needs a separate passed direct native visual review")
    exports = batch.get("exports", [])
    if len(exports) != 3 or len({item["source"] for item in exports}) != 3:
        raise ValueError("The batch must produce three distinct full fixture exports")
    for item in exports:
        evidence.checked(item["path"], item["sha256"])
        receipt_path = evidence.checked(item["receipt_path"], item["receipt_sha256"])
        receipt = load(receipt_path)
        if receipt.get("preview_seconds") is not None or receipt.get("output_sha256") != item["sha256"]:
            raise ValueError("The batch output must match its full-export receipt")
    verify_captures(batch, evidence)
    evidence.checked(ROOT / "scripts/desktop_batch.py", batch["batch_script_sha256"])
    for item in batch.get("helper_scripts", {}).values():
        source = Path(item["path"])
        if source.is_file() and digest(source) == item["sha256"]:
            evidence.checked(source, item["sha256"])
            continue
        binding_path = directory / "captured-helper-bindings.json"
        bindings = load(binding_path)
        if bindings.get("native_batch_sha256") != digest(path) or not bindings.get("reason"):
            raise ValueError("A changed development helper needs an exact native-producer-bound capture")
        matches = [entry for entry in bindings.get("files", []) if entry.get("original_path") == item["path"]
                   and entry.get("sha256") == item["sha256"]]
        if len(matches) != 1:
            raise ValueError("The original batch helper bytes were not preserved unambiguously")
        evidence.checked(matches[0]["captured_path"], item["sha256"])
        evidence.add(binding_path)
    evidence.tree(directory)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=BASE / "delivery/evaluation-evidence.zip")
    parser.add_argument("--offline-receipt", type=Path, required=True)
    parser.add_argument("--journey", type=Path, required=True, help="Original full journey directory")
    parser.add_argument("--current-journey", type=Path, required=True, help="Final-source full preview/playback/crop/cancel/retry journey and direct visual review")
    parser.add_argument("--batch", type=Path, required=True, help="Final source real three-file batch and direct visual review")
    parser.add_argument("--state-proof", type=Path, required=True, help="Explicit latest passed state-proof.json or its directory")
    parser.add_argument("--source-snapshot", type=Path, required=True, help="Current release-candidate source snapshot")
    parser.add_argument("--audio-before", type=Path, default=BASE / "evidence/audio-track-semantics.json")
    parser.add_argument("--audio-fixed", type=Path, required=True, help="Passed audio semantic fix receipt")
    parser.add_argument("--matrix", type=Path, default=BASE / "evidence/verification-matrix.json")
    parser.add_argument("--matrix-markdown", type=Path, default=BASE / "evidence/verification-matrix.md")
    parser.add_argument("--junit", type=Path, action="append", help="Additional final JUnit; all evidence/final*.xml are also included")
    parser.add_argument("--include-directory", type=Path, action="append", default=[], help="Additional explicit task evidence directory; regular local files only, no symlinks")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    evidence = Evidence()
    source_snapshot = verify_source_snapshot(args.source_snapshot, evidence)
    state_path, state, state_review = verify_state_proof(args.state_proof, evidence)
    producer, reconciled, reconciliation, visual_gap = verify_journey(args.journey, evidence)
    current_journey = verify_current_journey(args.current_journey, evidence)
    batch_path = verify_batch(args.batch, evidence)
    child_path, offline = verify_offline(args.offline_receipt, evidence)
    matrix = load(args.matrix)
    if not isinstance(matrix, dict) or not matrix or not local_file(args.matrix_markdown).read_text().strip():
        raise ValueError("Final verification matrix JSON and Markdown are required")
    evidence.add(args.matrix)
    evidence.add(args.matrix_markdown)
    before, fixed = load(args.audio_before), load(args.audio_fixed)
    semantic_keys = ("all_control_decoded_pcm_and_timing_preserved", "all_control_language_preserved",
                     "all_control_labels_preserved", "all_control_dispositions_preserved")
    passed_fixed = fixed.get("status") == "passed" or all(fixed.get(key) is True for key in semantic_keys)
    if not passed_fixed or any(fixed.get(key) is False for key in semantic_keys):
        raise ValueError("Audio semantic fix must pass decoded audio, language, label and disposition controls")
    if fixed.get("runtime_media_sha256") != digest(ROOT / "magic_upscale/media.py"):
        raise ValueError("Audio semantic fix receipt does not identify the current media engine")
    evidence.add(args.audio_before)
    evidence.add(args.audio_fixed)
    junit_paths = {local_file(path) for path in list((BASE / "evidence").glob("final*.xml")) + (args.junit or [])}
    if not junit_paths:
        raise ValueError("Final regression JUnit evidence is required")
    junit = [verify_junit(path, evidence) for path in sorted(junit_paths)]

    report_path = BASE / "evidence/benchmark-report.json"
    report = load(report_path)
    if report["passed"] != 24 or report["failed"] or report["pending"]:
        raise ValueError("The complete corrected matrix must pass before packaging evaluation evidence")
    for run in report["runs"]:
        for field, checksum in (("output", "output_sha256"), ("receipt", "receipt_sha256")):
            evidence.checked(run[field], run[checksum])
    metrics = load(BASE / "evidence/quality-metrics-color-fixed.json")
    if metrics.get("status") != "complete" or metrics.get("pending") or metrics.get("rejected"):
        raise ValueError("Final reconstruction metrics must be rerun after the corrected outputs complete")
    comparisons = BASE / "evidence/comparisons-color-fixed"
    comparison_manifest = load(comparisons / "manifest.json")
    if len(comparison_manifest["comparisons"]) != 24 or comparison_manifest["errors"]:
        raise ValueError("All24 corrected comparisons must be generated without errors")
    for result in comparison_manifest["comparisons"]:
        for item in result["files"]:
            evidence.checked(item["path"], item["sha256"])
    evidence.tree(comparisons)
    parity_path = BASE / "evidence/media-gate-parity/parity-comparison.json"
    parity = load(parity_path)
    if parity.get("source_model_settings_identical") is not True or parity.get("output_byte_identical") is not True:
        raise ValueError("Passed actual media-gate parity evidence is required")
    for key in ("baseline_receipt", "current_receipt"):
        evidence.checked(parity[key], parity[key + "_sha256"])
    for path in (BASE / "evidence").glob("audio*.json"):
        evidence.add(path)
    for path in (BASE / "evidence").glob("regression-suite*.json"):
        evidence.add(path)
    for name in ("benchmark-report.md", "benchmark-report.json", "quality-metrics-color-fixed.json",
                 "regression-suite.json", "build-clock.json", "decoded-audio-validation.json",
                 "recovery-audit.json", "ort-official-alternate-route.json"):
        evidence.add(BASE / "evidence" / name)
    for path in (BASE / "evidence").glob("source-snapshot-*.json"):
        evidence.add(path)
    evidence.tree(BASE / "evidence/media-gate-parity")
    for folder in ("desktop-batch-f630726", "desktop-batch-69161ed", "desktop-batch-412aff8", "offline-install-f630726", "offline-install-412aff8",
                   "xvfb-startup-investigation", "offline-xvfb-startup", "historical-readme-reconciliation"):
        evidence.tree(BASE / "evidence" / folder)
    # Retain audit findings and failed controls, but not reproducible pytest
    # scratch directories or the candidate's model-directory symlink.
    security = BASE / "evidence/security-audit"
    for path in sorted(security.rglob("*")):
        if "proposed-test-work" not in path.relative_to(security).parts and path.is_file():
            evidence.add(path)
    evidence.tree(BASE / "evidence/source-change-independent-audit")
    evidence.tree(BASE / "evidence/smoke-controller-independent-audit-v2")
    candidate = BASE / "evidence/source-change-candidate"
    for path in sorted(candidate.iterdir()):
        if path.is_file() and path.suffix in {".json", ".md", ".py", ".patch", ".xml", ".log"}:
            evidence.add(path)
        elif path.is_dir() and path.name.startswith("native-proof"):
            evidence.tree(path)
    evidence.tree(candidate / "snapshots")
    for directory in sorted((BASE / "evidence").glob("audio-matrix-audit-*")):
        evidence.tree(directory)
    for path in sorted((BASE / "evidence/helper-adaptation-candidate").iterdir()):
        if path.is_file() and path.suffix in {".json", ".md", ".py", ".patch", ".xml", ".log"}:
            evidence.add(path)
    evidence.tree(BASE / "evidence/helper-adaptation-candidate/historical-control-snapshots")
    for folder in ("desktop-state-proof-identity-candidate", "desktop-state-proof-identity-candidate-2",
                   "desktop-state-proof-identity-candidate-3"):
        evidence.tree(BASE / "evidence" / folder)
    for folder in ("color-repair", "stress", "stress-release", "endurance"):
        directory = BASE / "evidence" / folder
        if directory.is_dir():
            for path in directory.rglob("*"):
                if path.is_file() and path.suffix in {".json", ".md", ".png", ".xml", ".log"}:
                    evidence.add(path)
    for path in (BASE / "evidence").glob("offline-trace-accounting*.json"):
        evidence.add(path)
    for name in ("progress_monitor.py", "progress-timeline.jsonl"):
        evidence.add(BASE / "evidence" / name)
    evidence.tree(BASE / "evidence/progress-monitor-history")
    evidence.tree(BASE / "evidence/desktop-memory-control-identity-candidate")
    evidence.tree(BASE / "evidence/build-fb175b70")
    evidence.tree(BASE / "evidence/source-workflow-isolation")
    lock_path = BASE / "fixtures/fixture-lock.json"
    evidence.add(lock_path)
    fixture_lock = load(lock_path)
    for item in fixture_lock["fixtures"]:
        path = Path(item["path"])
        evidence.checked(path if path.is_absolute() else BASE / "fixtures" / path, item["sha256"])
    master = next(item for item in fixture_lock["sources"] if item["id"] == "procedural-product-master")
    path = Path(master["path"])
    evidence.checked(path if path.is_absolute() else BASE / "fixtures" / path, master["sha256"])
    for name in ("fixtures.md", "verification.md", "model-pack.md", "benchmark-protocol.md", "licenses.md", "upstream-evaluation.md"):
        evidence.add(ROOT / "docs" / name)
    for name in ("LICENSE", "LICENSE-MANIFEST.json"):
        evidence.add(ROOT / name)
    for directory in args.include_directory:
        evidence.tree(directory)
    evidence.add(Path(__file__))
    for path in (ROOT / "licenses").glob("model-*"):
        if path.is_file():
            evidence.add(path)
    record = {"schema_version": 2, "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "scope": "Color-corrected fixed-fixture outputs/comparisons, measured metrics, exact regression JUnit, current source snapshot, audio semantic before/fix, actual media-gate parity, original desktop journey with separate capture reconciliation and preserved visual gap, final-source full desktop journey and three-file batch, explicit later state-only proof, source-association audit/fix controls, independent matrix media readback, and complete clean offline X11 install artifacts. No Topaz output or native Mac test.",
              "collection_exclusions": "Reproducible pytest scratch work and candidate copied source/model symlinks are excluded; scoped patches, test scripts, native proof media/captures and passed/failed audit receipts are retained.",
              "mapping": "Original receipts retain absolute generation paths. Archive members preserve task-relative paths; use those members after extraction. Evidence can describe distinct source revisions; consult each source hash rather than assuming every earlier recording ran the final source.",
              "verification_inputs": {"matrix": str(args.matrix), "matrix_markdown": str(args.matrix_markdown),
                                      "additional_evidence_directories": [str(path.resolve()) for path in args.include_directory],
                                      "current_source_snapshot": str(args.source_snapshot),
                                      "source_tree_sha256": source_snapshot.get("source_tree_sha256"),
                                      "producer_journey": str(producer), "reconciled_journey": str(reconciled),
                                      "final_source_full_journey": str(current_journey),
                                      "final_three_file_batch": str(batch_path),
                                      "capture_reconciliation": str(reconciliation), "original_visual_gap": str(visual_gap),
                                      "supplementary_state_proof": str(state_path),
                                      "state_proof_scope": state.get("purpose"), "state_setup": state.get("setup_provenance", {}).get("method"),
                                      "state_review_original_gap": state_review.get("original_full_journey_gap"),
                                      "offline_host_receipt": str(args.offline_receipt), "offline_child_receipt": str(child_path),
                                      "offline_application_archive_sha256": offline["artifact_sha256"],
                                      "audio_before": str(args.audio_before), "audio_fixed": str(args.audio_fixed),
                                      "junit": junit},
              "files": [{"path": name, "bytes": path.stat().st_size, "sha256": digest(path)}
                        for name, path in sorted(evidence.files.items())]}
    if args.output.exists() and not args.replace:
        raise ValueError("Evidence archive exists; use --replace for this task-owned archive")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".evidence-", dir=args.output.parent) as temporary:
        stage = Path(temporary) / args.output.name
        with zipfile.ZipFile(stage, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for name, path in sorted(evidence.files.items()):
                archive.write(path, name)
            archive.writestr("EVIDENCE-MANIFEST.json", json.dumps(record, indent=2) + "\n")
        with zipfile.ZipFile(stage) as archive:
            for item in record["files"]:
                with archive.open(item["path"]) as handle:
                    if hashlib.file_digest(handle, "sha256").hexdigest() != item["sha256"]:
                        raise RuntimeError("Packaged evidence changed during collection: " + item["path"])
        stage.replace(args.output)
    receipt = {"artifact": str(args.output), "bytes": args.output.stat().st_size,
               "sha256": digest(args.output), "members": len(evidence.files) + 1}
    args.output.with_suffix(".json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

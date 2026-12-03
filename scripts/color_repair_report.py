#!/usr/bin/env python3
"""Reproduce the SDR conversion failure and repaired rerun using fixed controls.

Uses the development environment and existing system FFmpeg. No network,
weights, installation, frozen-fixture changes or runtime source changes occur.
The old trusted local Git source executes only in a temporary module namespace.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import av
import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def git(*arguments: str, binary=False):
    result = subprocess.run(["git", "--no-optional-locks", *arguments], cwd=ROOT, check=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout if binary else result.stdout.decode().strip()


def sha(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as data:
        for block in iter(lambda: data.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def record(path: Path, base: Path) -> dict:
    return {"filename": path.relative_to(base).as_posix(), "bytes": path.stat().st_size, "sha256": sha(path)}


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def errors(actual, reference) -> dict:
    delta = actual.astype(np.int16) - reference.astype(np.int16)
    absolute = np.abs(delta)
    axes = tuple(range(delta.ndim - 1))
    return {"mean_absolute_rgb_error": float(absolute.mean()),
            "mean_absolute_error_by_channel_rgb": np.mean(absolute, axis=axes).tolist(),
            "mean_signed_error_by_channel_rgb": np.mean(delta, axis=axes).tolist(),
            "absolute_error_percentiles": {str(p): float(np.percentile(absolute, p)) for p in (50, 90, 95, 99, 100)}}


def repaired_receipt_criteria(receipt: dict, expected_tags: dict) -> dict:
    return {
        "repaired_receipt_color_metadata_validated": receipt["validation"].get("color_metadata_matches_resolved_settings") is True,
        "repaired_receipt_source_tags_exact": receipt.get("color", {}).get("source_declared") == expected_tags,
        "repaired_receipt_resolved_tags_exact": receipt.get("color", {}).get("resolved_output_tags") == expected_tags,
        "repaired_receipt_no_assumptions_for_tagged_controls": receipt.get("color", {}).get("assumptions") == [],
    }


def measurements(actual: np.ndarray, reference: np.ndarray, model_rgb: np.ndarray,
                 source_rgb: np.ndarray, observed_tags: dict, expected_tags: dict,
                 receipt: dict, *, require_repaired_receipt: bool = False) -> dict:
    input_chips, output_shifts = [], []
    chip_values = []
    for index in range(8):
        x = index * 32 + 16
        delta = model_rgb[32:48, x - 8:x + 8].astype(np.int16) - source_rgb[32:48, x - 8:x + 8].astype(np.int16)
        input_chips.append(int(np.abs(delta).max()))
        x = index * 64 + 32
        area = (slice(None), slice(64, 96), slice(x - 16, x + 16), slice(None))
        shift = actual[area].astype(np.int16) - reference[area].astype(np.int16)
        output_shifts.append(np.mean(shift, axis=(0, 1, 2)).tolist())
        if index in (0, 1):
            chip_values.append({"chip": "black" if index == 0 else "white",
                                "observed_mean_rgb": np.mean(actual[area], axis=(0, 1, 2)).tolist(),
                                "reference_mean_rgb": np.mean(reference[area], axis=(0, 1, 2)).tolist(),
                                "mean_rgb_shift": output_shifts[-1]})
    largest_shift = float(np.max(np.abs(output_shifts)))
    gray = errors(actual[:, 208:240], reference[:, 208:240])
    criteria = {
        "inference_input_chip_max_error_at_most_3": max(input_chips) <= 3,
        "output_chip_mean_channel_shift_at_most_5": largest_shift <= 5,
        "gray_mean_absolute_rgb_error_at_most_3": gray["mean_absolute_rgb_error"] <= 3,
        "gray_absolute_rgb_error_p99_at_most_6": gray["absolute_error_percentiles"]["99"] <= 6,
        "matrix_range_primaries_transfer_tags_preserved": observed_tags == expected_tags,
        "all_16_frames_and_exact_timing_preserved": receipt["frames"] == 16 and receipt["validation"]["timing_preserved"],
    }
    if require_repaired_receipt:
        criteria.update(repaired_receipt_criteria(receipt, expected_tags))
    return {"pass": all(criteria.values()), "criteria": criteria,
            "failed_criteria": [key for key, passed in criteria.items() if not passed],
            "all_output_pixels": errors(actual, reference), "gray_ramp": gray,
            "input_first_frame_pixels": errors(model_rgb, source_rgb),
            "inference_input_chip_max_absolute_channel_errors": input_chips,
            "output_chip_mean_rgb_shifts": output_shifts,
            "largest_output_chip_mean_channel_shift": largest_shift,
            "black_white_constant_chip_values": chip_values,
            "observed_stream_tags": observed_tags, "expected_stream_tags": expected_tags}


def save_png(path: Path, pixels: np.ndarray) -> None:
    Image.fromarray(np.ascontiguousarray(pixels), "RGB").save(path, format="PNG", optimize=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-ref", default="4e17eb9")
    parser.add_argument("--output-dir", type=Path, default=ROOT.parent / "evidence/color-repair")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("Preserve existing repair evidence; choose an empty output directory")
    output.mkdir(parents=True, exist_ok=True)
    old_commit = git("rev-parse", args.old_ref + "^{commit}")
    current_commit = git("rev-parse", "HEAD")
    paths = ["magic_upscale/media.py", "magic_upscale/color.py", "tests/test_color.py"]
    source_records = []
    for filename in paths:
        path = ROOT / filename
        committed = git("show", current_commit + ":" + filename, binary=True)
        if path.read_bytes() != committed:
            raise ValueError("Commit the evaluated conversion/control source first: " + filename)
        source_records.append({**record(path, ROOT), "commit": current_commit,
                               "git_blob": git("rev-parse", current_commit + ":" + filename)})
    old_source = git("show", old_commit + ":magic_upscale/media.py", binary=True)
    helper_source = (ROOT / "tests/test_color.py").read_text()
    for criterion in ("<= 4", "<= 3", "largest_chip_shift <= 5", "float(np.mean(gray_error)) <= 3", "np.percentile(gray_error, 99) <= 6"):
        if criterion not in helper_source:
            raise ValueError("Existing test criteria changed; reconcile the report without loosening thresholds")
    helpers = runpy.run_path(str(ROOT / "tests/test_color.py"))
    original_ffmpeg = helpers["ffmpeg"]
    commands = []

    def logged_ffmpeg(*arguments, input=None):
        command = [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-threads", "2", "-filter_threads", "2", *map(str, arguments)]
        commands.append({"command": command, "stdin_bytes": len(input) if input is not None else 0,
                         "stdin_sha256": hashlib.sha256(input).hexdigest() if input is not None else None})
        return original_ffmpeg(*arguments, input=input)

    helpers["make_source"].__globals__["ffmpeg"] = logged_ffmpeg
    helpers["independent_rgb"].__globals__["ffmpeg"] = logged_ffmpeg
    from magic_upscale import media as repaired

    save_png(output / "known-bars-original-rgb.png", helpers["known_bars"]())
    results, strips = [], []
    started = time.monotonic()
    module_name = "_magic_upscale_color_repair_old_" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="magic-upscale-old-color-module-") as temporary:
        old_path = Path(temporary) / "old_media.py"
        old_path.write_bytes(old_source)
        spec = importlib.util.spec_from_file_location(module_name, old_path)
        old = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = old
        try:
            spec.loader.exec_module(old)
            for parameters in helpers["COLOR_CASES"]:
                matrix, transfer, color_code, color_range, range_code = parameters.values
                case = parameters.id
                folder = output / case
                folder.mkdir()
                source = folder / "input-control.mp4"
                helpers["make_source"](source, matrix, transfer, color_range)
                source_hash = sha(source)
                tags = {"colorspace": color_code, "color_range": range_code,
                        "color_primaries": color_code, "color_trc": color_code}
                assert helpers["stream_color"](source) == tags
                control = helpers["independent_rgb"](source, matrix, color_range, helpers["WIDTH"], helpers["HEIGHT"])
                original = helpers["known_bars"]()
                control_errors = []
                for index in range(8):
                    x = index * 32 + 16
                    delta = control[:, 32:48, x - 8:x + 8].astype(np.int16) - original[None, 32:48, x - 8:x + 8]
                    control_errors.append(int(np.abs(delta).max()))
                if max(control_errors) > 4:
                    raise ValueError("Independent input control failed existing <=4 constant-chip criterion")
                reference = np.repeat(np.repeat(control, 2, axis=1), 2, axis=2)
                save_png(folder / "source-native-reference.png", control[0])
                save_png(folder / "source-reference-nearest-2x.png", reference[0])
                row = {"case": case, "control_tags": tags, "independent_source_chip_errors": control_errors,
                       "independent_source_control_pass": True, "engines": {}}
                observed = {}
                for label, engine in (("old", old), ("repaired", repaired)):
                    destination = folder / (label + ".mp4")
                    model = helpers["NearestModel"]()
                    receipt = engine.process_video(source, destination, engine.Settings(scale=2, threads=2),
                                                   model, threading.Event(), None)
                    write_json(folder / (label + ".engine-receipt.json"), receipt)
                    actual = helpers["independent_rgb"](destination, matrix, color_range,
                                                         helpers["WIDTH"] * 2, helpers["HEIGHT"] * 2)
                    observed[label] = actual[0].copy()
                    save_png(folder / (label + ".png"), actual[0])
                    save_png(folder / (label + "-inference-input.png"), model.first_rgb)
                    row["engines"][label] = measurements(actual, reference, model.first_rgb, control[0],
                                                          helpers["stream_color"](destination), tags, receipt,
                                                          require_repaired_receipt=label == "repaired")
                assert sha(source) == source_hash, "Control input changed during comparison"
                strip = np.concatenate([reference[0], observed["old"], observed["repaired"]], axis=1)
                save_png(folder / "source-old-repaired-strip.png", strip)
                strips.append(strip)
                row["artifacts"] = [record(path, output) for path in sorted(folder.iterdir()) if path.is_file()]
                results.append(row)
        finally:
            sys.modules.pop(module_name, None)
    assert not old_path.exists(), "Temporary old source was not cleaned"
    assert module_name not in sys.modules
    save_png(output / "all-controls-source-old-repaired.png", np.concatenate(strips, axis=0))
    # Bind the result to unchanged source bytes even if another build is active.
    for value in source_records:
        assert sha(ROOT / value["filename"]) == value["sha256"], "Evaluated source changed during the report"
    old_failed = [row["case"] for row in results if not row["engines"]["old"]["pass"]]
    repaired_passed = [row["case"] for row in results if row["engines"]["repaired"]["pass"]]
    report = {"schema_version": 1, "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "purpose": "Worst observed technical color-conversion failure, pinned old-code reproduction, fix and unchanged-criterion rerun.",
              "scope": "SDR RGB/YUV matrix/range correctness only. Nearest-neighbor stub isolates conversion/export; no neural restoration, identity/text fidelity, Topaz quality or model-parity claim.",
              "old_engine": {"source_commit": old_commit, "filename": "magic_upscale/media.py",
                             "git_blob": git("rev-parse", old_commit + ":magic_upscale/media.py"),
                             "bytes": len(old_source), "sha256": hashlib.sha256(old_source).hexdigest(),
                             "execution": "Trusted local Git source loaded into unique temporary Python module namespace; temporary code and module removed after execution."},
              "repaired_engine_and_controls": source_records,
              "report_generator": record(Path(__file__).resolve(), ROOT),
              "pass_criteria_source": {"filename": "tests/test_color.py", "sha256": sha(ROOT / "tests/test_color.py"),
                                       "lines": "95-141; existing constant-chip/control and gray-ramp limits unchanged",
                                       "control_max_error": 4, "inference_chip_max_error": 3,
                                       "output_chip_mean_channel_shift": 5, "gray_mae": 3, "gray_p99": 6},
              "reference": "System FFmpeg independently generates tagged lossless-H264 controls and explicitly decodes the declared matrix/range to full RGB. Source reference is nearest-expanded 2x for spatial alignment. Metrics cover all16 frames; PNGs show exact first-frame pixels without smoothing or annotations.",
              "strip_order_left_to_right": ["independently decoded source reference, nearest2x", "old export", "repaired export"],
              "strip_order_top_to_bottom": [row["case"] for row in results],
              "old_failure_cases": old_failed, "repaired_pass_cases": repaired_passed,
              "repair_rerun_pass": bool(old_failed) and len(repaired_passed) == 4,
              "temporary_old_code_cleaned": True, "elapsed_seconds": time.monotonic() - started,
              "runtime": {"python": sys.version, "pyav": av.__version__, "pyav_ffmpeg_libraries": av.library_versions,
                          "independent_ffmpeg": subprocess.run([shutil.which("ffmpeg"), "-version"], check=True, capture_output=True, text=True).stdout.splitlines()[0]},
              "commands": commands, "cases": results}
    rows = []
    for row in results:
        before, after = row["engines"]["old"], row["engines"]["repaired"]
        rows.append(f"| {row['case']} | {'PASS' if before['pass'] else 'FAIL'} | {before['largest_output_chip_mean_channel_shift']:.3f} | {before['gray_ramp']['mean_absolute_rgb_error']:.3f} | {'PASS' if after['pass'] else 'FAIL'} | {after['largest_output_chip_mean_channel_shift']:.3f} | {after['gray_ramp']['mean_absolute_rgb_error']:.3f} |")
    readme = "\n".join([
        "# SDR color repair: old failure and repaired rerun", "",
        "Technical color correctness only. Both engines use the same development interpreter/PyAV runtime and a nearest-neighbor stub. No learned model, Topaz output, proprietary weight or neural-quality comparison is involved.", "",
        f"Old media source: `{old_commit}`. Repaired media/color/control source: `{current_commit}`, with exact file hashes in report.json. Old code executes only in a temporary isolated module and is removed afterward. Frozen fixtures and application source are unchanged.", "",
        "| Independent control | Old result | Old max chip mean RGB shift | Old gray MAE | Repaired result | Repaired max chip mean RGB shift | Repaired gray MAE |",
        "| --- | --- | ---: | ---: | --- | ---: | ---: |", *rows, "",
        "Unchanged tests/test_color.py criteria: validated source constant-chip maximum error ≤4; model-input constant-chip maximum error ≤3; output constant-chip mean channel shift ≤5; gray-ramp MAE ≤3 and p99 ≤6; exact declared matrix/range/primaries/transfer tags and all16-frame presentation timing preserved. Aggregate/channel errors and black/white sample values are diagnostic additions, not relaxed pass criteria.", "",
        "The repaired engine also must pass the existing test's new receipt assertions: color metadata was validated, source/resolved tags match exactly, and tagged controls required no assumptions. Those new receipt fields did not exist before the fix; old pixel failures are judged by the same physical color/timing thresholds, rather than counting missing new-format receipt fields as color failures.", "",
        "Each strip is source reference → old export → repaired export. Source reference is independently FFmpeg-decoded and nearest-expanded2x. PNG pixel samples are exact, with no interpolation, annotations or contrast enhancement. Metrics cover all16 frames; images show frame0.", "",
        "![All four controls, source then old then repaired](all-controls-source-old-repaired.png)", "",
        "The JSON report retains every metric, exact source identity, runtime version, generation/decode command and per-file hash. SHA256SUMS covers retained generated inputs, outputs, receipts, PNGs, this README and report.json. The two input/source artifact identities remain distinct. No frozen fixture is modified.", "",
        "Reproduce in a fresh empty evidence directory using the existing dev environment:", "",
        "```sh", ".venv/bin/python scripts/color_repair_report.py --output-dir ../evidence/color-repair-rerun", "```", "",
    ])
    (output / "README.md").write_text(readme)
    report["artifacts"] = [record(path, output) for path in sorted(output.rglob("*")) if path.is_file()]
    write_json(output / "report.json", report)
    files = [path for path in sorted(output.rglob("*")) if path.is_file() and path.name != "SHA256SUMS"]
    (output / "SHA256SUMS").write_text("".join(sha(path) + "  " + path.relative_to(output).as_posix() + "\n" for path in files))
    print(json.dumps({"status": "repair_rerun_passed" if report["repair_rerun_pass"] else "repair_rerun_failed",
                      "old_failed_cases": old_failed, "repaired_passed_cases": repaired_passed,
                      "report": str(output / "report.json"), "temporary_old_code_cleaned": True}, indent=2))
    return 0 if report["repair_rerun_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

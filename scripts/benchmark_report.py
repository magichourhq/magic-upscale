#!/usr/bin/env python3
"""Build a local report from verified completed benchmark receipts. Offline."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import itertools
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT.parent / "evidence/benchmarks-color-fixed")
    parser.add_argument("--output", type=Path, default=ROOT.parent / "evidence/benchmark-report.md")
    args = parser.parse_args()
    fixtures = ROOT.parent / "fixtures"
    lock_path = fixtures / "fixture-lock.json"
    lock = json.loads(lock_path.read_text())
    rows = []
    for fixture, family, scale, preset in itertools.product(lock["fixtures"], ("nomos", "realesrgan"), (2, 4), ("Preserve Detail", "Clean Compression")):
        name = f"{fixture['id']}-{family}-{scale}x-{preset.lower().replace(' ', '-')}.mp4"
        output = args.directory / name
        receipt_path = Path(str(output) + ".receipt.json")
        row = {"fixture": fixture["id"], "model_family": family, "scale": scale, "preset": preset, "status": "pending"}
        if receipt_path.is_file() and output.is_file():
            receipt = json.loads(receipt_path.read_text())
            source = fixtures / fixture["path"]
            checks = receipt["validation"]
            valid = (sha(source) == fixture["sha256"] == receipt["source_sha256"]
                     and sha(output) == receipt["output_sha256"] and receipt["original_unchanged"]
                     and receipt["settings"]["scale"] == scale and receipt["settings"]["preset"] == preset
                     and receipt.get("preview_seconds") is None
                     and all(checks.get(key) is True for key in ("decoded", "timing_preserved", "audio_bitstream_preserved", "color_metadata_matches_resolved_settings")))
            if not valid:
                raise ValueError(f"Completed receipt does not verify its current source/output/settings: {receipt_path}")
            row.update(status="passed", model=receipt["model"]["name"],
                       frames=receipt["frames"], width=receipt["width"], height=receipt["height"],
                       wall_seconds=receipt["wall_seconds_including_model_load"], peak_rss_mib=receipt["peak_process_rss_bytes"] / 1024**2,
                       output=str(output), output_sha256=sha(output), receipt=str(receipt_path), receipt_sha256=sha(receipt_path),
                       source_tree_sha256=receipt["source_tree_sha256"],
                       color_assumptions=receipt["color"]["assumptions"])
        elif Path(str(output) + ".failure.json").is_file():
            row.update(status="failed", failure=json.loads(Path(str(output) + ".failure.json").read_text()))
        rows.append(row)
    passed = sum(row["status"] == "passed" for row in rows)
    failed = sum(row["status"] == "failed" for row in rows)
    stamp = datetime.now(timezone.utc).isoformat()
    report = {"generated_at_utc": stamp, "fixture_lock_sha256": sha(lock_path), "expected_runs": 24,
              "passed": passed, "failed": failed, "pending": 24 - passed - failed, "runs": rows,
              "method": "One headless subprocess per full export, two CPU inference threads, serial matrix. Wall time includes model loading, hashing, inference, encoding and validation. Headless worker high-water RSS includes its Python runtime, model and codecs; it excludes the Qt desktop process, other processes and accelerator memory. Shared-host contention is uncontrolled; no repeated-run uncertainty estimate. These export measurements do not measure time to a user-accepted result.",
              "topaz": "Untested: no local authorized Topaz outputs, runtime or peak-memory measurements are available.",
              "quality": "Decode/timing/audio/color correctness is verified. Fidelity, flicker and invented-detail superiority are not inferred from successful exports or speed."}
    lines = ["# Fixed-fixture benchmark results", "", f"Generated {stamp}. {passed}/24 passed; {failed} failed; {24-passed-failed} pending.", "", report["method"], "", report["topaz"], "", report["quality"], "",
             "| Fixture | Model | Scale | Preset | Status | Wall seconds | Headless worker peak RSS MiB |",
             "| --- | --- | --- | --- | --- | ---: | ---: |"]
    for row in rows:
        lines.append(f"| {row['fixture']} | {row.get('model', row['model_family'])} | {row['scale']}× | {row['preset']} | {row['status']} | {row['wall_seconds']:.2f} | {row['peak_rss_mib']:.2f} |" if row['status'] == 'passed' else
                     f"| {row['fixture']} | {row['model_family']} | {row['scale']}× | {row['preset']} | {row['status']} | — | — |")
    lines += ["", "Detailed JSON beside this report retains source/output/receipt hashes, source fingerprints and declared color assumptions. Frozen inputs with unspecified matrix/range use the disclosed BT.601/limited assumption; no metadata certainty is invented.", "",
              "The CGI face and synthetic product are disclosed substitutes. These measurements do not establish photographic-face fidelity, filmed-product performance, temporal-model equivalence, or Apple Silicon performance.", ""]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines))
    args.output.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"report": str(args.output), "passed": passed, "failed": failed, "pending": 24-passed-failed}))
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())

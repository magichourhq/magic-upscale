#!/usr/bin/env python3
"""Stream RGB reconstruction metrics for the frozen synthetic product clip.

No inference, downloads, installs, media mutations or decoded frame files.
Missing completed 2x benchmark receipts remain explicitly pending. This is a
synthetic reconstruction diagnostic, not a text/face/flicker quality verdict.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys
import time

import av
import numpy as np
from PIL import Image, __version__ as pillow_version


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from magic_upscale.color import frame_to_rgb, resolve_color


EXPECTED_FRAMES = 96
RATE = Fraction(24, 1)
TRUE_TEXT = ["MAGIC UPSCALE", "LOCAL RESTORE", "SERIES 2048", "NET 250 mL", "LOT MH-1202", "ABC 0O1Il8B"]


def sha256(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def mse(delta):
    values = delta.astype(np.int32)
    return int(np.sum(values * values, dtype=np.int64)) / values.size


def psnr(value):
    # JSON null plus perfect_rgb_match avoids nonstandard JSON Infinity.
    return None if value == 0 else 10 * math.log10(255 ** 2 / value)


def self_check():
    a = np.full((2, 3, 3), 255, dtype=np.int16)
    assert mse(a) == 65025
    assert psnr(mse(a)) == 0
    assert mse(a - a) == 0 and psnr(0) is None
    assert abs(psnr(1) - 48.1308036086791) < 1e-12


def video_info(path):
    with av.open(str(path), "r", options={"protocol_whitelist": "file"}) as container:
        streams = list(container.streams.video)
        if len(streams) != 1:
            raise RuntimeError(f"Expected one video track: {path}")
        stream = streams[0]
        duration = (Fraction(stream.duration) * stream.time_base if stream.duration is not None else
                    Fraction(container.duration, av.time_base) if container.duration is not None else None)
        if duration is None or abs(duration - 4) > Fraction(1, 1000):
            raise RuntimeError(f"Expected the frozen four-second clip, observed {duration}: {path}")
        return {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size,
                "width": stream.width, "height": stream.height, "codec": stream.codec_context.name,
                "pixel_format": stream.codec_context.format.name,
                "time_base": str(stream.time_base), "average_rate": str(stream.average_rate),
                "declared_frames": stream.frames, "duration_seconds_rational": str(duration),
                "sample_aspect_ratio": str(stream.sample_aspect_ratio or Fraction(1, 1)),
                "codec_color_metadata": {key: int(getattr(stream.codec_context, key)) for key in
                                         ("colorspace", "color_range", "color_primaries", "color_trc")}}


def frame_metadata(frame, index):
    if frame.pts is None or frame.time_base is None:
        raise RuntimeError("A decoded comparison frame has no presentation timestamp")
    instant = frame.pts * frame.time_base
    # The lossless Matroska master uses millisecond timestamps. Frozen MP4 and
    # outputs preserve finer timestamps. Matching frame index is valid only
    # after checking every frame against the known 24fps generated timeline.
    if abs(instant - Fraction(index, 24)) > Fraction(1, 1000):
        raise RuntimeError(f"Frame {index} is not aligned to the frozen 24fps sequence: {instant}")
    return {"index": index, "pts": frame.pts, "time_base": str(frame.time_base),
            "presentation_time_rational": str(instant), "duration_units": frame.duration}


def label_box(index):
    """Exact label geometry from prepare_fixtures.py:make_product, at 768x432."""
    phase = index / 24
    x = round(244 + 22 * math.sin(phase * .8))
    y = round(58 + 4 * math.cos(phase))
    return x + 52, y + 65, x + 228, y + 282


def compare(master, source, output=None):
    """Retain only current RGB frames and previous residuals, never a sequence."""
    started = time.monotonic()
    paths = [master, source] if output is None else [master, source, output]
    information = [video_info(path) for path in paths]
    if (information[0]["width"], information[0]["height"]) != (768, 432):
        raise RuntimeError("Lossless product master must be 768x432")
    if (information[1]["width"], information[1]["height"]) != (384, 216):
        raise RuntimeError("Frozen compressed product input must be 384x216")
    if output is not None and (information[2]["width"], information[2]["height"]) != (768, 432):
        raise RuntimeError("Only native 2x product outputs at the master raster are compared")
    rows, previous = [], {"full_frame": None, "moving_label_region": None}
    with ExitStack() as stack:
        iterators, streams, reformatters, color_specs = [], [], [], []
        for path in paths:
            container = stack.enter_context(av.open(str(path), "r", options={"protocol_whitelist": "file"}))
            stream = container.streams.video[0]
            stream.codec_context.thread_count = 1
            stream.thread_type = "SLICE"
            iterators.append(iter(container.decode(stream)))
            streams.append(stream)
            reformatters.append(av.video.reformatter.VideoReformatter())
            color_specs.append(None)
        for index in range(EXPECTED_FRAMES):
            frames = [next(iterator, None) for iterator in iterators]
            if any(frame is None for frame in frames):
                raise RuntimeError(f"A compared clip ended before fixed frame {index}")
            timestamps = [frame_metadata(frame, index) for frame in frames]
            if output is not None and timestamps[1]["presentation_time_rational"] != timestamps[2]["presentation_time_rational"]:
                raise RuntimeError(f"Output PTS differs from the frozen input at frame {index}")
            rgb_frames = []
            for slot, (frame, stream, reformatter) in enumerate(zip(frames, streams, reformatters)):
                if slot == 0 and frame.format.name == "bgr0":
                    # The lossless fixture master stores RGB as packed B,G,R,0.
                    # This is a channel-layout conversion, with no YUV matrix,
                    # quantization, resize or color interpretation involved.
                    frame = frame.reformat(format="rgb24")
                    information[slot]["rgb_layout_normalization"] = "Lossless bgr0 to rgb24 channel layout only before shared full-range RGB helper."
                spec = resolve_color(frame, stream.codec_context)
                if color_specs[slot] is None:
                    color_specs[slot] = spec
                    information[slot]["decoded_color_resolution"] = spec.receipt()
                elif spec.signature != color_specs[slot].signature:
                    raise RuntimeError(f"Color metadata changes within compared clip {paths[slot]} at frame {index}")
                rgb_frames.append(frame_to_rgb(frame, stream.codec_context, spec=spec, reformatter=reformatter))
            truth, low = rgb_frames[:2]
            candidate = (np.asarray(Image.fromarray(low).resize((768, 432), Image.Resampling.LANCZOS))
                         if output is None else rgb_frames[2])
            if candidate.shape != truth.shape:
                raise RuntimeError("Decoded candidate and lossless master dimensions differ")
            residual = candidate.astype(np.int16) - truth.astype(np.int16)
            x1, y1, x2, y2 = label_box(index)
            regions = {"full_frame": residual, "moving_label_region": residual[y1:y2, x1:x2]}
            row = {"index": index, "timestamps": {"master": timestamps[0], "frozen_input": timestamps[1]},
                   "label_box_xyxy_at_master_resolution": [x1, y1, x2, y2]}
            if output is not None:
                row["timestamps"]["output"] = timestamps[2]
            for region, error in regions.items():
                value = mse(error)
                row[region] = {"mse_rgb_8bit": value, "psnr_db": psnr(value), "perfect_rgb_match": value == 0,
                               "temporal_error_variation_mse": None if previous[region] is None else mse(error - previous[region])}
                previous[region] = error.copy()
            rows.append(row)
        if any(next(iterator, None) is not None for iterator in iterators):
            raise RuntimeError("A compared clip contains more than the frozen 96 frames")
    aggregate = {}
    for region in previous:
        error = sum(row[region]["mse_rgb_8bit"] for row in rows) / len(rows)
        variations = [row[region]["temporal_error_variation_mse"] for row in rows[1:]]
        aggregate[region] = {"mse_rgb_8bit": error, "psnr_db": psnr(error), "perfect_rgb_match": error == 0,
                             "mean_temporal_error_variation_mse": sum(variations) / len(variations),
                             "frame_pairs": len(variations)}
    return {"status": "measured", "master": information[0], "frozen_input": information[1],
            "candidate": information[2] if output is not None else {"kind": "in-memory Pillow Lanczos 2x", "width": 768, "height": 432, "additional_output_encoding": False},
            "decoded_frames": len(rows), "aggregate": aggregate, "per_frame": rows,
            "analysis_wall_seconds": time.monotonic() - started}


def completed_candidate(path, source_hash):
    receipt_path = Path(str(path) + ".receipt.json")
    if not receipt_path.is_file() or not path.is_file():
        return None
    receipt = json.loads(receipt_path.read_text())
    checks = receipt.get("validation", {})
    if receipt.get("source_sha256") != source_hash or receipt.get("output_sha256") != sha256(path):
        raise RuntimeError("Completed output/receipt source or result checksum does not match")
    if receipt.get("settings", {}).get("scale") != 2 or receipt.get("preview_seconds") is not None or receipt.get("frames") != EXPECTED_FRAMES:
        raise RuntimeError("Receipt is not a complete 96-frame 2x export")
    if not all(checks.get(key) is True for key in ("decoded", "timing_preserved", "audio_bitstream_preserved", "color_metadata_matches_resolved_settings")):
        raise RuntimeError("Receipt lacks passed decoding/timing/audio/color validation")
    return {"path": str(receipt_path), "sha256": sha256(receipt_path), "settings": receipt["settings"], "model": receipt.get("model")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=ROOT.parent / "fixtures")
    parser.add_argument("--benchmarks", type=Path, default=ROOT.parent / "evidence/benchmarks")
    parser.add_argument("--output", type=Path, default=ROOT.parent / "evidence/quality-metrics.json")
    args = parser.parse_args()
    self_check()
    fixture_root = args.fixtures.resolve()
    master = fixture_root / "source/procedural-product-master.mkv"
    source = fixture_root / "frozen/synthetic-product-text.mp4"
    lock_path = fixture_root / "fixture-lock.json"
    lock = json.loads(lock_path.read_text())
    master_lock = next(item for item in lock["sources"] if item["id"] == "procedural-product-master")
    source_lock = next(item for item in lock["fixtures"] if item["id"] == "synthetic-product-text")
    if sha256(master) != master_lock["sha256"] or sha256(source) != source_lock["sha256"]:
        raise RuntimeError("Master or frozen input no longer matches the fixture lock")
    result = {"schema_version": 2, "generated_at_utc": datetime.now(timezone.utc).isoformat(),
              "status": "partial", "fixture_lock": {"path": str(lock_path), "sha256": sha256(lock_path)},
              "script_sha256": sha256(Path(__file__)), "color_helper_sha256": sha256(ROOT / "magic_upscale/color.py"),
              "versions": {"pyav": av.__version__, "numpy": np.__version__, "pillow": pillow_version},
              "method": {"pixels": "Decoded RGB uint8, equal weight for every channel and pixel; MSE = mean squared candidate-minus-master error, PSNR = 10 log10(255^2/MSE). Aggregate PSNR derives from aggregate MSE, not mean frame PSNR.",
                         "alignment": "Exactly 96 frames by index; every PTS checked against i/24 within 1 ms because the lossless Matroska master quantizes to ms. Model output PTS must equal frozen input PTS exactly. Declared duration must be four seconds within 1 ms.",
                         "color_conversion": "Shared magic_upscale.color.frame_to_rgb, explicit YUV matrix/range to full-range RGB with decoded-frame metadata and codec-context fallback. Per-clip resolved tags and unknown-metadata assumptions are recorded. Changes within one clip are rejected. Includes the PyAV16 distinct-RGB-matrix workaround used by inference and playback.",
                         "label_region": "Known moving label rectangle from scripts/prepare_fixtures.py:make_product. It includes label background and glyphs; it is not character recognition.",
                         "temporal_error_variation": "Mean square of the change in reconstruction residual between adjacent frames. Full-frame version has no motion compensation; label-region version follows only the known synthetic label translation. Neither is a perceptual flicker measurement.",
                         "baseline": "Decoded compressed frozen input enlarged with Pillow Lanczos in memory. Baseline has no additional lossy output encode; model measurements include their H.264 export. This is a pipeline reconstruction comparison, not an isolated model experiment.",
                         "execution": "Serial, one decoder thread per open clip; frame arrays retained only for the current pair and previous residuals. No full-frame image files or inference jobs."},
              "limitations": ["PSNR/MSE do not identify invented, substituted or legible letters, face identity, perceptual quality or flicker.", "Background and flat label pixels influence the scores. Higher PSNR is not declared a quality winner.", "Synthetic planar packshot only; no real product, photographic face, generative-AI face or Topaz comparison."],
              "text_truth": TRUE_TEXT,
              "ocr": {"available": shutil.which("tesseract") is not None, "status": "not run" if shutil.which("tesseract") else "unavailable", "note": "No OCR engine or language models installed/downloaded. Visual character fidelity remains a separate check."},
              "baseline": compare(master, source), "model_outputs": [], "pending": [], "rejected": []}
    for model in ("nomos", "realesrgan"):
        for preset in ("Preserve Detail", "Clean Compression"):
            name = f"synthetic-product-text-{model}-2x-{preset.lower().replace(' ', '-')}.mp4"
            path = args.benchmarks.resolve() / name
            try:
                receipt = completed_candidate(path, source_lock["sha256"])
                if receipt is None:
                    result["pending"].append({"model": model, "preset": preset, "path": str(path), "reason": "Completed output and its validated receipt are not both present"})
                    continue
                measurements = compare(master, source, path)
                result["model_outputs"].append({"model": model, "preset": preset, "completed_receipt": receipt, **measurements})
            except Exception as exc:
                result["rejected"].append({"model": model, "preset": preset, "path": str(path), "error": str(exc)})
    result["status"] = "failed" if result["rejected"] else "partial" if result["pending"] else "complete"
    result["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    temporary.replace(args.output)
    print(json.dumps({"status": result["status"], "output": str(args.output.resolve()),
                      "baseline": result["baseline"]["aggregate"], "measured_model_outputs": len(result["model_outputs"]),
                      "pending": len(result["pending"]), "rejected": result["rejected"]}, indent=2))
    return int(bool(result["rejected"]))


if __name__ == "__main__":
    raise SystemExit(main())

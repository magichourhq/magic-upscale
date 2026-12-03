#!/usr/bin/env python3
"""Anonymous exact-PTS playback/crop kit; no inference or quality verdict.

Private assignments are loaded inside this program only. Public output has
A/B/C labels and anonymous hashes, never assignment values or model names.
Only completed verified 2x Preserve Detail outputs qualify. Pending fixtures
skip without polling, and completed kits are checksum/recipe cached.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import av
import numpy as np
from av.video.reformatter import VideoReformatter
from PIL import Image

from magic_upscale.color import apply_output_color, frame_to_rgb, resolve_color, rgb_to_yuv420
from magic_upscale.media import _Audio, _Timeline, _validate_export, probe
from scripts.comparison_outputs import GAP, HEADER, FOOTER, crop_pixels, make_panel
from scripts.verify_decoded_audio import compare as compare_audio

LETTERS = ("A", "B", "C")
BASELINE = "source_lanczos"
ROLES = {BASELINE, "nomos_2x_preserve", "realesrgan_2x_preserve"}
COLOR = resolve_color(SimpleNamespace(colorspace=1, color_range=1, color_primaries=1, color_trc=1))


def sha(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def atomic_json(path, value):
    descriptor, name = tempfile.mkstemp(prefix=".receipt-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(value, handle, indent=2)
            handle.write("\n")
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def instant(frame):
    if frame.pts is None or frame.time_base is None or frame.duration <= 0:
        raise ValueError("Missing exact presentation timing")
    return frame.pts * Fraction(frame.time_base)


def verify_inputs(entry, args):
    if set(entry["assignments"]) != set(LETTERS) or set(entry["assignments"].values()) != ROLES or set(entry["inputs"]) != ROLES:
        raise ValueError("Private assignment schema mismatch")
    paths = {role: Path(item["path"]).resolve(strict=True) for role, item in entry["inputs"].items()}
    source = paths[BASELINE]
    if source.parent != args.fixtures or source.suffix.lower() != ".mp4":
        raise ValueError("Source is outside frozen fixtures")
    info = probe(source)
    if info["duration"] is None or info["duration"] > 4.1:
        raise ValueError("Fixture exceeds bounded4.1seconds")
    receipts = {}
    for role, path in paths.items():
        if sha(path) != entry["inputs"][role]["sha256"]:
            raise ValueError("Private input checksum mismatch")
        if role == BASELINE:
            continue
        if path.parent != args.benchmarks:
            raise ValueError("Candidate is outside current benchmark directory")
        receipt = json.loads(Path(str(path) + ".receipt.json").read_text())
        if (receipt["source_sha256"] != sha(source) or receipt["output_sha256"] != sha(path)
                or Path(receipt["source"]).resolve() != source or Path(receipt["destination"]).resolve() != path
                or receipt.get("preview_seconds") is not None or not receipt.get("original_unchanged")
                or receipt["settings"]["scale"] != 2 or receipt["settings"]["preset"] != "Preserve Detail"
                or not all(receipt["validation"].get(key) for key in ("decoded", "timing_preserved", "audio_bitstream_preserved"))
                or receipt["frames"] > 300):
            raise ValueError("Candidate lacks matching completed full2xPreserveDetail receipt")
        receipts[role] = receipt
    return paths, receipts


def generate(fixture, entry, args):
    paths, receipts = verify_inputs(entry, args)
    source = paths[BASELINE]
    # Include private salt/seed and full input metadata in an opaque cache
    # fingerprint; never publish the actual letter-to-input association.
    recipe = {"private_configuration_sha256": hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest(),
              "script_sha256": sha(__file__), "input_sha256_sorted": sorted(sha(path) for path in paths.values()),
              "scale": 2, "preset": "Preserve Detail", "filmstrip_minimum_interval_seconds": 0.125,
              "source_crop_box_xyxy": entry["source_crop_box_xyxy"]}
    prefix = f"{fixture}-ABC"
    target, saved = args.directory / f"{prefix}-full-frame.mp4", args.directory / f"{prefix}-playback.json"
    if saved.is_file() and target.is_file():
        existing = json.loads(saved.read_text())
        if existing["recipe"] == recipe and all(Path(item["path"]).is_file() and sha(item["path"]) == item["sha256"] for item in existing["files"]):
            return {"fixture": fixture, "status": "cached", "receipt": str(saved)}
        raise ValueError("Existing anonymous kit differs; use a fresh directory")
    if target.exists() or saved.exists() or list(args.directory.glob(f"{prefix}-filmstrip-*.png")):
        raise ValueError("Incomplete anonymous kit exists; preserve it and use a fresh directory")
    timing = _Timeline(presentation=True)
    samples, sheets, pending_rows = [], [], []
    next_sample = None
    box = tuple(map(int, entry["source_crop_box_xyxy"]))
    with tempfile.TemporaryDirectory(prefix=f".{prefix}-attempt-", dir=args.directory) as temporary_dir, ExitStack() as stack:
        attempt = Path(temporary_dir)
        temporary = attempt / "playback.mp4"
        containers = {role: stack.enter_context(av.open(str(path), options={"protocol_whitelist": "file"})) for role, path in paths.items()}
        streams = {role: container.streams.video[0] for role, container in containers.items()}
        for stream in streams.values():
            stream.codec_context.thread_count = 2
        first = streams[BASELINE]
        width, height = first.width * 2, first.height * 2
        raster = (3 * width + 2 * GAP, height + HEADER + FOOTER)
        sar = Fraction(first.sample_aspect_ratio or 1)
        if not (0 <= box[0] < box[2] <= first.width and 0 <= box[1] < box[3] <= first.height):
            raise ValueError("Source crop lies outside native raster")
        iterators = {role: iter(container.decode(streams[role])) for role, container in containers.items() if role != BASELINE}
        decoders = {role: VideoReformatter() for role in paths}
        encoder = VideoReformatter()
        count, durations = 0, {}

        def flush_sheet():
            if not pending_rows:
                return
            sheet = Image.new("RGB", (pending_rows[0].width, sum(row.height for row in pending_rows)), (16, 20, 27))
            y = 0
            for row in pending_rows:
                sheet.paste(row, (0, y))
                y += row.height
            path = attempt / f"{prefix}-filmstrip-{len(sheets) + 1:02d}.png"
            sheet.save(path)
            sheets.append(path)
            pending_rows.clear()

        with av.open(str(temporary), "w", format="mp4", options={"movflags": "+faststart", "avoid_negative_ts": "disabled"}) as output:
            output.metadata["title"] = "Anonymous synchronized A/B/C review; source audio copied; no quality verdict"
            video = output.add_stream("libx264", rate=first.average_rate or first.guessed_rate or 24)
            video.width, video.height, video.pix_fmt = *raster, "yuv420p"
            video.time_base = video.codec_context.time_base = first.time_base
            video.codec_context.thread_count = 2
            video.codec_context.sample_aspect_ratio = sar
            video.options = {"preset": "veryfast", "crf": "14", "bf": "0", "tune": "zerolatency"}
            apply_output_color(video.codec_context, COLOR)
            audio = {stream.index: _Audio(stream) for stream in containers[BASELINE].streams.audio}
            copied = {stream.index: output.add_stream_from_template(stream) for stream in containers[BASELINE].streams.audio}

            def mux(packet):
                duration = durations.pop(packet.pts * packet.time_base) / packet.time_base
                if duration.denominator != 1:
                    raise ValueError("Encoder cannot preserve exact duration")
                packet.duration = int(duration)
                output.mux(packet)

            for packet in containers[BASELINE].demux():
                if packet.stream.type == "video":
                    for frame in packet.decode():
                        stamp = instant(frame)
                        if count >= 300 or (timing.first is not None and stamp - timing.first > Fraction(41, 10)):
                            raise ValueError("Decode exceeds bounded fixture size")
                        images = {BASELINE: Image.fromarray(frame_to_rgb(frame, first.codec_context, reformatter=decoders[BASELINE])).resize((width, height), Image.Resampling.LANCZOS)}
                        for role, iterator in iterators.items():
                            candidate = next(iterator, None)
                            if candidate is None or instant(candidate) != stamp or (candidate.width, candidate.height) != (width, height):
                                raise ValueError("Candidate/source raster or rational PTS mismatch")
                            images[role] = Image.fromarray(frame_to_rgb(candidate, streams[role].codec_context, reformatter=decoders[role]))
                        ordered = [images[entry["assignments"][letter]] for letter in LETTERS]
                        footer = f"Frame {count} | PTS {stamp} | Source audio copied | No quality verdict"
                        panel = make_panel(ordered, LETTERS, footer)
                        if panel.size != raster:
                            raise ValueError("Panel raster mismatch")
                        if next_sample is None or stamp >= next_sample:
                            pending_rows.append(make_panel([crop_pixels(image, box, 2) for image in ordered], LETTERS,
                                                           f"Frame {count} | PTS {stamp} | Source box {box} | Native output pixels", size=12))
                            samples.append({"frame_index": count, "pts": str(stamp), "source_crop_box_xyxy": list(box),
                                            "sheet": len(sheets) + 1, "row_zero_based": len(pending_rows) - 1})
                            next_sample = stamp + Fraction(1, 8)
                            if len(pending_rows) >= 6:
                                flush_sheet()
                        rendered = rgb_to_yuv420(np.asarray(panel), COLOR, encoder)
                        rendered.pts, rendered.time_base, rendered.duration = frame.pts, frame.time_base, frame.duration
                        timing.add(frame.pts, frame.time_base, frame.duration)
                        durations[stamp] = frame.duration * frame.time_base
                        for encoded in video.encode(rendered):
                            mux(encoded)
                        count += 1
                elif packet.stream.type == "audio" and packet.size:
                    audio[packet.stream.index].add(packet)
                    packet.stream = copied[packet.stream.index]
                    output.mux(packet)
            if any(next(iterator, None) is not None for iterator in iterators.values()) or any(receipt["frames"] != count for receipt in receipts.values()):
                raise ValueError("Candidate/source frame counts differ")
            for packet in video.encode(None):
                mux(packet)
        flush_sheet()
        validation = _validate_export(temporary, timing, list(audio.values()), None, raster, 2, sar, COLOR)
        pcm = compare_audio(source, temporary)
        if not pcm["passed"]:
            raise ValueError("Independent source-audio PCM/timing check failed")
        if sorted(sha(path) for path in paths.values()) != recipe["input_sha256_sorted"]:
            raise ValueError("An input changed during playback generation")
        files = []
        for original, destination in [(temporary, target), *[(path, args.directory / path.name) for path in sheets]]:
            os.link(original, destination)
            files.append({"path": str(destination), "sha256": sha(destination), "bytes": destination.stat().st_size})
        result = {"schema_version": 1, "created_at_utc": datetime.now(timezone.utc).isoformat(), "fixture": fixture,
                  "recipe": recipe, "labels": list(LETTERS), "comparison_video": str(target), "frames": count,
                  "video_timeline": timing.receipt(), "dimensions": list(raster), "sample_aspect_ratio": str(sar),
                  "validation": validation, "audio_validation": pcm, "comparison_color": COLOR.receipt(),
                  "audio": "All source audio tracks copied for comparison playback only; independently decoded PCM/timing matched.",
                  "filmstrip": {"maximum_sampling_fps": 8, "selection": "First due source frame, then at least1/8second between selected source PTS; at most6time rows per sheet.",
                                "samples": samples, "coordinates": "Same source-native crop box and2x output pixels as the existing anonymous still panels."},
                  "encoding": "Full-frame review video is a labeled libx264 CRF14 comparison encode. PNG filmstrips preserve the displayed decoded RGB crops; no enhancement runs here.",
                  "quality_assessment": "Not performed. Playback kit only; no flicker score, temporal winner, human validation or Topaz output.", "files": files}
        atomic_json(saved, result)
    return {"fixture": fixture, "status": "generated", "receipt": str(saved), "frames": count, "filmstrip_samples": len(samples)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    comparisons = ROOT.parent / "evidence/comparisons-color-fixed"
    parser.add_argument("--mapping", type=Path, default=comparisons / "private/blind-mapping.json")
    parser.add_argument("--fixtures", type=Path, default=ROOT.parent / "fixtures/frozen")
    parser.add_argument("--benchmarks", type=Path, default=ROOT.parent / "evidence/benchmarks-color-fixed")
    parser.add_argument("--directory", type=Path, default=comparisons / "blind/playback")
    args = parser.parse_args()
    args.mapping, args.fixtures, args.benchmarks, args.directory = [getattr(args, key).resolve() for key in ("mapping", "fixtures", "benchmarks", "directory")]
    args.directory.mkdir(parents=True, exist_ok=True)
    # Never print, export or assign public names to these private values.
    mapping = json.loads(args.mapping.read_text())
    runs, skipped = [], []
    for source in sorted(args.fixtures.glob("*.mp4")):
        fixture = source.stem
        if fixture not in mapping.get("fixtures", {}):
            skipped.append({"fixture": fixture, "reason": "Private anonymous assignment/current paired inputs pending; no polling."})
            continue
        try:
            result = generate(fixture, mapping["fixtures"][fixture], args)
            runs.append(result)
            print(json.dumps(result), flush=True)
        except Exception as exc:
            # Raw exceptions may contain private input paths/assignments. Keep
            # console and public receipts anonymous rather than printing them.
            skipped.append({"fixture": fixture, "reason": "Kit not completed; input verification, timing, or existing-artifact check failed.", "error_type": type(exc).__name__})
    manifest = {"schema_version": 1, "created_at_utc": datetime.now(timezone.utc).isoformat(), "runs": runs, "skipped": skipped,
                "private_mapping_sha256": sha(args.mapping), "assignment_values_disclosed": False,
                "quality_assessment": "Not performed; anonymous playback/filmstrip kit only.", "no_inference": True, "no_network": True}
    atomic_json(args.directory / "manifest.json", manifest)
    print(json.dumps({"manifest": str(args.directory / "manifest.json"), "completed_kits": len(runs), "skipped_fixtures": len(skipped), "quality_assessment": "Not performed"}), flush=True)
    return 0 if runs else 1


if __name__ == "__main__":
    raise SystemExit(main())

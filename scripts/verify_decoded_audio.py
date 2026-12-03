#!/usr/bin/env python3
"""Independently compare decoded audio in completed full benchmark exports.

Only aggregate hashes/counts/layouts/timestamps are retained. No PCM file,
customer-media export, network access, inference or preview-equivalence claim.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import time

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def file_hash(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class AudioTrack:
    def __init__(self, stream):
        self.index = stream.index
        self.codec = stream.codec_context.name
        self.layout = stream.codec_context.layout.name
        self.channels = [channel.name for channel in stream.codec_context.layout.channels]
        self.rate = stream.codec_context.sample_rate
        self.pcm = hashlib.sha256()
        self.timestamps = hashlib.sha256()
        self.samples = self.frames = 0
        self.first = self.last = self.end = None
        self.dtypes = set()
        self.gaps = []

    def add(self, frame):
        if frame.pts is None or frame.time_base is None:
            raise ValueError(f"Decoded audio track {self.index} has a frame with no presentation timestamp.")
        channels = [channel.name for channel in frame.layout.channels]
        if frame.sample_rate != self.rate or frame.layout.name != self.layout or channels != self.channels:
            raise ValueError(f"Decoded audio track {self.index} changes sample rate or channel layout.")
        values = frame.to_ndarray()
        # Canonical interleaving is independent of planar/packed storage and
        # decoder frame boundaries. Preserve exact decoded sample bits, with
        # little-endian dtype, rather than resampling/rounding floating PCM.
        if frame.format.is_planar:
            values = values.reshape(len(channels), frame.samples).T
        else:
            values = values.reshape(frame.samples, len(channels))
        canonical = np.ascontiguousarray(values, dtype=values.dtype.newbyteorder("<"))
        if np.issubdtype(canonical.dtype, np.floating) and not np.isfinite(canonical).all():
            raise ValueError(f"Decoded audio track {self.index} contains non-finite PCM samples.")
        self.dtypes.add(canonical.dtype.str)
        self.pcm.update(canonical.tobytes())
        instant = frame.pts * Fraction(frame.time_base)
        duration = Fraction(frame.samples, frame.sample_rate)
        if self.end is not None and instant != self.end:
            self.gaps.append({"frame_index": self.frames, "expected_start": str(self.end), "actual_start": str(instant)})
        self.timestamps.update(f"{instant.numerator}/{instant.denominator}:{frame.samples}/{frame.sample_rate}\n".encode("ascii"))
        self.first = instant if self.first is None else self.first
        self.last, self.end = instant, instant + duration
        self.samples += frame.samples
        self.frames += 1

    def result(self):
        return {"stream_index": self.index, "codec": self.codec, "layout": self.layout,
                "channel_order": self.channels, "sample_rate": self.rate,
                "sample_dtype": sorted(self.dtypes), "samples_per_channel": self.samples,
                "decoded_frames": self.frames, "interleaved_pcm_sha256": self.pcm.hexdigest(),
                "frame_timestamps_sha256": self.timestamps.hexdigest(),
                "first_frame_pts": str(self.first) if self.first is not None else None,
                "last_frame_pts": str(self.last) if self.last is not None else None,
                "decoded_sample_endpoint": str(self.end) if self.end is not None else None,
                "discontinuities": self.gaps}


def decoded_audio(path):
    with av.open(str(Path(path).resolve(strict=True)), options={"protocol_whitelist": "file"}) as container:
        ordered = list(container.streams.audio)
        tracks = {stream.index: AudioTrack(stream) for stream in ordered}
        for stream in ordered:
            stream.codec_context.thread_count = 2
        for packet in container.demux():
            if packet.stream.type != "audio":
                continue
            for frame in packet.decode():
                tracks[packet.stream.index].add(frame)
        return [tracks[stream.index].result() for stream in ordered]


def compare(source, output):
    original, exported = decoded_audio(source), decoded_audio(output)
    checks = {"all_audio_tracks_present": len(original) == len(exported)}
    differences = []
    keys = ["codec", "layout", "channel_order", "sample_rate", "sample_dtype", "samples_per_channel",
            "decoded_frames", "interleaved_pcm_sha256", "frame_timestamps_sha256", "first_frame_pts",
            "last_frame_pts", "decoded_sample_endpoint", "discontinuities"]
    for ordinal, (left, right) in enumerate(zip(original, exported)):
        changed = {key: {"source": left[key], "output": right[key]} for key in keys if left[key] != right[key]}
        if changed:
            differences.append({"audio_track_ordinal": ordinal, "differences": changed})
    checks.update(decoded_pcm_identical=checks["all_audio_tracks_present"] and not any(
        item["differences"].keys() & {"interleaved_pcm_sha256", "samples_per_channel", "layout", "channel_order", "sample_rate", "sample_dtype"}
        for item in differences),
        decoded_frame_timing_identical=checks["all_audio_tracks_present"] and not any(
        item["differences"].keys() & {"decoded_frames", "frame_timestamps_sha256", "first_frame_pts", "last_frame_pts", "decoded_sample_endpoint", "discontinuities"}
        for item in differences))
    return {"source_audio": original, "output_audio": exported, "checks": checks,
            "differences": differences, "passed": all(checks.values()) and not differences}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmarks", type=Path, default=ROOT.parent / "evidence/benchmarks")
    parser.add_argument("--report", type=Path, default=ROOT.parent / "evidence/decoded-audio-validation.json")
    parser.add_argument("--source", type=Path, help="Optional explicit full source/output pair.")
    parser.add_argument("--output-video", type=Path)
    args = parser.parse_args()
    started = time.monotonic()
    runs, skipped = [], []
    if bool(args.source) != bool(args.output_video):
        parser.error("--source and --output-video must be supplied together")
    if args.source:
        inputs = [(None, {"source": str(args.source), "destination": str(args.output_video), "preview_seconds": None})]
    else:
        inputs = []
        for path in sorted(args.benchmarks.glob("*.mp4.receipt.json")):
            try:
                receipt = json.loads(path.read_text())
                if receipt.get("preview_seconds") is not None:
                    skipped.append({"receipt": str(path), "reason": "Preview prefix; full-source PCM equivalence is not applicable."})
                    continue
                inputs.append((path, receipt))
            except (OSError, ValueError) as exc:
                skipped.append({"receipt": str(path), "reason": str(exc)})
    for receipt_path, receipt in inputs:
        source, output = Path(receipt["source"]), Path(receipt["destination"])
        try:
            before = {"source": file_hash(source), "output": file_hash(output)}
            if receipt_path is not None and (before["source"] != receipt["source_sha256"] or before["output"] != receipt["output_sha256"]):
                raise ValueError("Source/output bytes differ from their completed benchmark receipt.")
            result = compare(source, output)
            if before != {"source": file_hash(source), "output": file_hash(output)}:
                raise ValueError("An input changed during independent decoded-audio verification.")
            result.update(source=str(source), output=str(output), hashes=before,
                          benchmark_receipt=str(receipt_path) if receipt_path else None)
        except (OSError, ValueError, KeyError, av.FFmpegError) as exc:
            result = {"source": str(source), "output": str(output), "passed": False, "error": str(exc)}
        runs.append(result)
        print(json.dumps({"output": str(output), "passed": result["passed"], "tracks": len(result.get("source_audio", [])), "error": result.get("error")}), flush=True)
    for path in sorted(args.benchmarks.glob("*.mp4.progress.json")) if not args.source else []:
        output = Path(str(path).removesuffix(".progress.json"))
        if not Path(str(output) + ".receipt.json").exists():
            skipped.append({"output": str(output), "reason": "No completed full benchmark receipt yet."})
    report = {"schema_version": 1, "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "method": "Independent PyAV reads/decode, all audio tracks, two codec threads. Canonical interleaved exact PCM sample bits and decoded-frame presentation timestamps. No resampling and no raw PCM retained.",
              "scope": "Completed full exports only. Preview prefixes are excluded from full-source equivalence.",
              "pyav": av.__version__, "runs": runs, "skipped": skipped,
              "completed_full_outputs_checked": len(runs), "passed": bool(runs) and all(run["passed"] for run in runs),
              "elapsed_seconds": time.monotonic() - started}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.report.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(args.report)
    print(json.dumps({"report": str(args.report), "checked": len(runs), "skipped": len(skipped), "passed": report["passed"]}), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

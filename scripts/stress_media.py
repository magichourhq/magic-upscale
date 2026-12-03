#!/usr/bin/env python3
"""Prepare or explicitly run a bounded, synthetic 1080p -> 4x stress matrix.

The default only prepares four self-generated frames, short AAC and cheap
model-bound controls. --worker and --matrix explicitly enable real inference.
No frozen fixture, model pack, application code or existing output is changed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import av
import numpy as np
from av.video.reformatter import VideoReformatter
from PIL import Image, ImageDraw

from magic_upscale.color import apply_output_color, frame_to_rgb, resolve_color, rgb_to_yuv420
from magic_upscale.media import probe
from scripts.verify_decoded_audio import compare as compare_audio, decoded_audio

WIDTH, HEIGHT, SCALE = 1920, 1080, 4
POINTS = (0, 40, 120, 240)
DURATIONS = (40, 80, 120, 80)
TIME_BASE = Fraction(1, 1000)
PRESETS = ("Preserve Detail", "Clean Compression")
FAMILIES = ("nomos", "realesrgan")
SPEC = resolve_color(SimpleNamespace(colorspace=1, color_range=1, color_primaries=1, color_trc=1))
# Original, hand-coded 5x7 geometric lettering; no external font files.
GLYPHS = {
    "A": "01110/10001/10001/11111/10001/10001/10001", "B": "11110/10001/10001/11110/10001/10001/11110",
    "C": "01111/10000/10000/10000/10000/10000/01111", "D": "11110/10001/10001/10001/10001/10001/11110",
    "E": "11111/10000/10000/11110/10000/10000/11111", "F": "11111/10000/10000/11110/10000/10000/10000",
    "G": "01111/10000/10000/10111/10001/10001/01111", "H": "10001/10001/10001/11111/10001/10001/10001",
    "I": "11111/00100/00100/00100/00100/00100/11111", "J": "00111/00010/00010/00010/10010/10010/01100",
    "K": "10001/10010/10100/11000/10100/10010/10001", "L": "10000/10000/10000/10000/10000/10000/11111",
    "M": "10001/11011/10101/10101/10001/10001/10001", "N": "10001/11001/10101/10011/10001/10001/10001",
    "O": "01110/10001/10001/10001/10001/10001/01110", "P": "11110/10001/10001/11110/10000/10000/10000",
    "Q": "01110/10001/10001/10001/10101/10010/01101", "R": "11110/10001/10001/11110/10100/10010/10001",
    "S": "01111/10000/10000/01110/00001/00001/11110", "T": "11111/00100/00100/00100/00100/00100/00100",
    "U": "10001/10001/10001/10001/10001/10001/01110", "V": "10001/10001/10001/10001/10001/01010/00100",
    "W": "10001/10001/10001/10101/10101/10101/01010", "X": "10001/10001/01010/00100/01010/10001/10001",
    "Y": "10001/10001/01010/00100/00100/00100/00100", "Z": "11111/00001/00010/00100/01000/10000/11111",
    "0": "01110/10001/10011/10101/11001/10001/01110", "1": "00100/01100/00100/00100/00100/00100/01110",
    "2": "01110/10001/00001/00010/00100/01000/11111", "3": "11110/00001/00001/01110/00001/00001/11110",
    "4": "00010/00110/01010/10010/11111/00010/00010", "5": "11111/10000/10000/11110/00001/00001/11110",
    "6": "01110/10000/10000/11110/10001/10001/01110", "7": "11111/00001/00010/00100/01000/01000/01000",
    "8": "01110/10001/10001/01110/10001/10001/01110", "9": "01110/10001/10001/01111/00001/00001/01110",
    ":": "00000/00100/00100/00000/00100/00100/00000", ".": "00000/00000/00000/00000/00000/00100/00100",
    "-": "00000/00000/00000/11111/00000/00000/00000", "/": "00001/00010/00010/00100/01000/01000/10000",
}


def now():
    return datetime.now(timezone.utc).isoformat()


def file_hash(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(value, handle, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def source_snapshot():
    digest = hashlib.sha256()
    for path in sorted((ROOT / "magic_upscale").glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def bitmap_text(draw, xy, text, scale=2, fill=(235, 238, 242)):
    x0, y0 = xy
    for ordinal, character in enumerate(text.upper()):
        for y, row in enumerate(GLYPHS.get(character, "00000/" * 6 + "00000").split("/")):
            for x, bit in enumerate(row):
                if bit == "1":
                    px, py = x0 + (ordinal * 6 + x) * scale, y0 + y * scale
                    draw.rectangle((px, py, px + scale - 1, py + scale - 1), fill=fill)


def synthetic_frame(index):
    image = Image.new("RGB", (WIDTH, HEIGHT), (25, 29, 36))
    draw = ImageDraw.Draw(image)
    # Stable geometry deliberately crosses the model's 128-source-pixel cores.
    for x in range(0, WIDTH, 32):
        draw.line((x, 0, x, HEIGHT - 1), fill=(42, 48, 57), width=1)
    for y in range(0, HEIGHT, 32):
        draw.line((0, y, WIDTH - 1, y), fill=(42, 48, 57), width=1)
    colors = [(235, 235, 235), (235, 210, 25), (25, 205, 225), (30, 200, 55),
              (220, 45, 200), (215, 45, 35), (40, 65, 220), (12, 12, 12)]
    for number, color in enumerate(colors):
        left = 64 + number * 224
        draw.rectangle((left, 96, left + 223, 240), fill=color)
    bitmap_text(draw, (64, 32), "MAGIC UPSCALE STRESS 1920X1080 TO 7680X4320", 4)
    bitmap_text(draw, (64, 272), "SELF GENERATED GEOMETRY COLOR AND SMALL TEXT", 3)
    for row, scale in enumerate((1, 2, 3)):
        bitmap_text(draw, (64, 336 + row * 40), "SMALL TEXT ABCDEFGHIJKLMNOPQRSTUVWXYZ 0123456789", scale)
    for x in range(64, WIDTH - 64, 16):
        draw.line((x, 470, x + 260, 790), fill=(190, 195, 205), width=1)
    for radius in range(16, 210, 16):
        draw.ellipse((960 - radius, 620 - radius, 960 + radius, 620 + radius), outline=(220, 145, 40), width=2)
    for x in range(64, WIDTH - 64, 128):
        draw.line((x, 820, x, 1016), fill=(80, 165, 210), width=1)
        bitmap_text(draw, (x + 3, 830), str(x), 1)
    # A one-pixel checkerboard and fine stripes remain stable across frames.
    yy, xx = np.indices((128, 256))
    checker = np.repeat(np.where((xx + yy) % 2 == 0, 215, 45).astype(np.uint8)[..., None], 3, axis=2)
    image.paste(Image.fromarray(checker), (1456, 864))
    draw.rectangle((132 + index * 96, 900, 204 + index * 96, 972), fill=(220, 60 + index * 30, 70), outline=(250, 250, 250), width=2)
    bitmap_text(draw, (64, 1024), f"FRAME {index + 1}/4 PTS {POINTS[index]} MS", 3)
    return np.asarray(image)


def generate_fixture(path):
    """Streaming four-frame preparation; no full-frame sequence retained."""
    descriptor, temporary = tempfile.mkstemp(prefix=".synthetic-1080p.partial-", suffix=".mp4", dir=path.parent)
    os.close(descriptor)
    try:
        with av.open(temporary, "w", format="mp4", options={"movflags": "+faststart", "avoid_negative_ts": "disabled"}) as container:
            video = container.add_stream("libx264", rate=25)
            video.width, video.height, video.pix_fmt = WIDTH, HEIGHT, "yuv420p"
            video.time_base = video.codec_context.time_base = TIME_BASE
            video.codec_context.sample_aspect_ratio = Fraction(1, 1)
            video.codec_context.thread_count = 2
            video.options = {"preset": "veryfast", "crf": "16", "bf": "0", "tune": "zerolatency"}
            apply_output_color(video.codec_context, SPEC)
            audio = container.add_stream("aac", rate=48000)
            audio.layout, audio.bit_rate = "mono", 64000
            audio.codec_context.thread_count = 2
            reformatter = VideoReformatter()
            durations = {Fraction(point, 1000): Fraction(duration, 1000) for point, duration in zip(POINTS, DURATIONS)}

            def mux(packet):
                duration = durations.pop(packet.pts * packet.time_base) / packet.time_base
                if duration.denominator != 1:
                    raise RuntimeError("Synthetic fixture encoder cannot represent exact frame duration.")
                packet.duration = int(duration)
                container.mux(packet)

            for index, point in enumerate(POINTS):
                frame = rgb_to_yuv420(synthetic_frame(index), SPEC, reformatter)
                frame.pts, frame.time_base, frame.duration = point, TIME_BASE, DURATIONS[index]
                for packet in video.encode(frame):
                    mux(packet)
            for packet in video.encode(None):
                mux(packet)
            # Original synthesized tone, extending beyond video as a timing control.
            for offset in range(0, 19200, 1024):
                count = min(1024, 19200 - offset)
                instant = (np.arange(count, dtype=np.float64) + offset) / 48000
                tone = (0.08 * np.sin(2 * np.pi * 440 * instant) + 0.025 * np.sin(2 * np.pi * 660 * instant)).astype(np.float32)[None]
                frame = av.AudioFrame.from_ndarray(tone, format="fltp", layout="mono")
                frame.pts, frame.time_base, frame.sample_rate = offset, Fraction(1, 48000), 48000
                for packet in audio.encode(frame):
                    container.mux(packet)
            for packet in audio.encode(None):
                container.mux(packet)
        with open(temporary, "rb") as handle:
            os.fsync(handle.fileno())
        os.link(temporary, path)  # Atomic no-clobber fixture commit.
    finally:
        Path(temporary).unlink(missing_ok=True)


def video_facts(path, expected_dimensions):
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        if len(container.streams.video) != 1:
            raise ValueError("Expected exactly one video stream.")
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 2
        pts, final_endpoint, color = [], None, None
        for frame in container.decode(stream):
            if (frame.width, frame.height) != expected_dimensions or frame.pts is None or frame.duration <= 0:
                raise ValueError("Wrong raster or missing video PTS/duration.")
            spec = resolve_color(frame, stream.codec_context)
            if spec.signature != SPEC.signature:
                raise ValueError(f"Unexpected color tags: {spec.output_tags}")
            color = spec.receipt()
            pts.append(str(frame.pts * frame.time_base))
            final_endpoint = str((frame.pts + frame.duration) * frame.time_base)
        return {"dimensions": list(expected_dimensions), "frames": len(pts), "presentation_pts": pts,
                "final_video_endpoint": final_endpoint, "container_start_us": container.start_time,
                "container_duration_us": container.duration, "pixel_format": stream.codec_context.format.name,
                "sample_aspect_ratio": str(stream.sample_aspect_ratio or Fraction(1, 1)), "color": color}


def bound_controls(directory):
    """Exercise the real model's early guard without loading/invoking weights."""
    from magic_upscale.model import Model

    class ForbiddenSession:
        calls = 0

        def run(self, *args, **kwargs):
            self.calls += 1
            raise RuntimeError("Bound control reached inference; preflight guard failed.")

    session = ForbiddenSession()
    model = object.__new__(Model)
    model.scale, model.tile, model.halo, model.core = 4, 192, 32, 128
    model.session, model.input, model.output = session, SimpleNamespace(name="input"), SimpleNamespace(name="output")
    runs = []
    for name, width, height in (("area", 2000, 1064), ("axis", 2050, 16)):
        before = set(directory.iterdir())
        error = None
        try:
            model.enhance(np.empty((height, width, 3), np.uint8), PRESETS[0], 4, threading.Event())
        except ValueError as exc:
            error = str(exc)
        passed = error is not None and "bound" in error.lower() and session.calls == 0 and set(directory.iterdir()) == before
        runs.append({"control": name, "source_dimensions": [width, height], "requested_dimensions": [width * 4, height * 4],
                     "requested_pixels": width * height * 16, "error": error, "inference_calls": session.calls,
                     "export_function_called": False, "no_output_artifacts_created": set(directory.iterdir()) == before, "passed": passed})
    return {"method": "Actual Model.enhance pre-allocation guard with an inference-forbidden session sentinel; no ONNX session/weights loaded and no export attempted. This does not claim media.py rejects before opening its staging container.",
            "limits": {"native_or_output_pixels": 34000000, "longest_native_or_output_axis": 8192},
            "runs": runs, "passed": all(run["passed"] for run in runs)}


def prepare(args):
    args.fixture_dir.mkdir(parents=True, exist_ok=True)
    args.directory.mkdir(parents=True, exist_ok=True)
    source, lock_path = args.fixture_dir / "synthetic-1080p-four-frames.mp4", args.fixture_dir / "lock.json"
    if source.exists() or lock_path.exists():
        if not source.is_file() or source.is_symlink() or not lock_path.is_file():
            raise ValueError("Existing stress fixture is incomplete/unsafe; preserve it and choose a new --fixture-dir.")
        lock = json.loads(lock_path.read_text())
        if lock["fixture_sha256"] != file_hash(source):
            raise ValueError("Stress fixture differs from its frozen hash; no replacement was attempted.")
    else:
        generate_fixture(source)
        facts = video_facts(source, (WIDTH, HEIGHT))
        if facts["frames"] != 4 or facts["presentation_pts"] != [str(point * TIME_BASE) for point in POINTS] or facts["final_video_endpoint"] != "8/25":
            raise ValueError(f"Synthetic fixture's rational timeline is wrong: {facts}")
        lock = {"schema_version": 1, "created_at_utc": now(), "fixture": str(source), "fixture_sha256": file_hash(source),
                "fixture_bytes": source.stat().st_size, "argv": [sys.executable, *sys.argv],
                "generator": str(Path(__file__).resolve()), "generator_sha256": file_hash(__file__),
                "rights": {"origin": "Original procedural geometry, original hand-coded 5x7 bitmap lettering and locally synthesized 440/660Hz tone. No third-party/customer media, external font, account, network call or paid API.",
                           "license": "CC0-1.0", "creator": "Magic Upscale implementation task", "source_media": []},
                "role": "Additional four-frame maximum-raster stress fixture; does not replace or alter the three frozen quality fixtures or offline model pack.",
                "recipe": {"source_dimensions": [WIDTH, HEIGHT], "output_dimensions": [WIDTH * 4, HEIGHT * 4],
                           "output_pixels": WIDTH * HEIGHT * 16, "frames": 4, "pts_ms": list(POINTS), "durations_ms": list(DURATIONS),
                           "video_codec": "libx264 CRF16 veryfast, B0, two threads", "audio": "mono AAC64k, 48000Hz, 19200 locally synthesized input samples", "color": SPEC.receipt()},
                "video": facts, "probe": probe(source), "pyav": av.__version__}
        atomic_json(lock_path, lock)
    current_facts = video_facts(source, (WIDTH, HEIGHT))
    if (current_facts["frames"] != 4 or current_facts["presentation_pts"] != [str(point * TIME_BASE) for point in POINTS] or
            current_facts["final_video_endpoint"] != "8/25" or current_facts != lock["video"]):
        raise ValueError("Prepared fixture's decoded timeline/color facts no longer match the stress lock.")
    source_audio = decoded_audio(source)
    if (len(source_audio) != 1 or source_audio[0]["layout"] != "mono" or source_audio[0]["sample_rate"] != 48000 or
            source_audio[0]["samples_per_channel"] < 19200 or Fraction(source_audio[0]["first_frame_pts"]) != 0 or
            Fraction(source_audio[0]["decoded_sample_endpoint"]) < Fraction(2, 5)):
        raise ValueError("Prepared fixture's locally generated AAC/timing control is invalid.")
    controls = bound_controls(args.directory)
    report = {"prepared_at_utc": now(), "mode": "prepare-only", "argv": [sys.executable, *sys.argv], "fixture_lock": str(lock_path),
              "fixture_sha256": lock["fixture_sha256"], "bounds": controls, "large_exports_started": False,
              "source_video": current_facts, "source_decoded_audio": source_audio,
              "next_command": [sys.executable, str(Path(__file__).resolve()), "--matrix", "--fixture-dir", str(args.fixture_dir), "--directory", str(args.directory)],
              "passed": controls["passed"]}
    atomic_json(args.directory / "preparation.json", report)
    if not controls["passed"]:
        raise ValueError("A cheap maximum-size rejection control failed; see preparation.json.")
    return source, lock


def resources():
    status = {"free_disk_bytes": os.statvfs(ROOT).f_bavail * os.statvfs(ROOT).f_frsize}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                status["available_memory_bytes"] = int(line.split()[1]) * 1024
    except OSError:
        pass
    return status


def process_rss(pid):
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


def terminate_owned(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)


def pixel_crops(output, directory):
    """Copy only bounded YUV crops, avoiding a full 8K RGB allocation."""
    directory.mkdir(parents=True, exist_ok=True)
    records = []
    # All coordinates even for 4:2:0; each center is a 512-output-pixel core edge.
    regions = ((3840, 1792, 512, 512), (1792, 2816, 512, 512), (5888, 3328, 512, 512))
    with av.open(str(output), options={"protocol_whitelist": "file"}) as container:
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 2
        for ordinal, frame in enumerate(container.decode(stream)):
            if ordinal not in (0, 3):
                continue
            if frame.format.name != "yuv420p":
                raise ValueError("Stress crop reader expects the verified yuv420p export.")
            for region, (left, top, width, height) in enumerate(regions):
                crop = av.VideoFrame(width, height, "yuv420p")
                for plane_index, (source_plane, target_plane) in enumerate(zip(frame.planes, crop.planes)):
                    divisor = 1 if plane_index == 0 else 2
                    source_view = np.ndarray((source_plane.height, source_plane.line_size), np.uint8, buffer=source_plane)
                    target_view = np.ndarray((target_plane.height, target_plane.line_size), np.uint8, buffer=target_plane)
                    target_view.fill(0)
                    target_view[:, :width // divisor] = source_view[top // divisor:(top + height) // divisor,
                                                                 left // divisor:(left + width) // divisor]
                # PyAV16 frames expose matrix/range but not writable
                # primaries/transfer fields. The explicit shared spec supplies
                # all conversion semantics; stream tags were verified above.
                crop.colorspace, crop.color_range = SPEC.matrix_code, SPEC.range_code
                path = directory / f"frame-{ordinal:02d}-region-{region}.png"
                if path.exists():
                    raise ValueError(f"Refusing to overwrite an existing diagnostic crop: {path}")
                Image.fromarray(frame_to_rgb(crop, spec=SPEC)).save(path)
                records.append({"frame_index": ordinal, "source_presentation_pts": str(frame.pts * frame.time_base),
                                "output_box": [left, top, width, height], "source_box": [left // 4, top // 4, width // 4, height // 4],
                                "path": str(path), "sha256": file_hash(path)})
    return {"purpose": "Actual output crops crossing tiled-inference core boundaries, retained for inspection. No seam/fidelity score or quality verdict is inferred from successful export.", "crops": records}


def worker(args, source, lock, family, preset):
    name = f"synthetic-1080p-{family}-4x-{preset.lower().replace(' ', '-')}"
    output = args.directory / f"{name}.mp4"
    receipt_path = Path(str(output) + ".receipt.json")
    audit_path = args.directory / f"{name}.stress.json"
    started = time.monotonic()
    source_tree = source_snapshot()
    run = {"started_at_utc": now(), "model_family": family, "scale": 4, "preset": preset, "source": str(source), "output": str(output),
           "fixture_sha256": lock["fixture_sha256"], "source_tree_sha256": source_tree, "status": "running", "threads": 2,
           "claims": {"topaz": "untested", "native_macos": "untested", "quality_superiority": "not established", "scope": "Four synthetic frames; not sustained-duration, photographic, face, or production-load proof."}}
    atomic_json(audit_path, run)
    try:
        if file_hash(source) != lock["fixture_sha256"]:
            raise ValueError("Prepared source hash changed before worker start.")
        state = resources()
        run["resources_before"] = state
        if state["free_disk_bytes"] < 101 * 1024 ** 3:
            raise ValueError("Need at least 101GiB free before stress export to preserve the 100GiB disk reserve.")
        if state.get("available_memory_bytes", 4 * 1024 ** 3) < 4 * 1024 ** 3:
            raise ValueError("Fewer than 4GiB currently available; defer this explicit stress export until memory is available.")
        reused = output.exists() and receipt_path.exists()
        if output.exists() and not reused:
            raise ValueError("An output exists without a complete receipt; preserve it and choose a new --directory.")
        if reused:
            benchmark = json.loads(receipt_path.read_text())
            if benchmark.get("source_tree_sha256") != source_tree:
                raise ValueError("Existing stress output used different app source; choose a new --directory.")
            run["reused_completed_benchmark"] = True
        else:
            command = [sys.executable, str(ROOT / "scripts/benchmark.py"), "--worker", "--input", str(source), "--output", str(output),
                       "--model", family, "--scale", "4", "--preset", preset]
            run["benchmark_argv"] = command
            environment = {**os.environ, "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2", "MKL_NUM_THREADS": "2", "NUMEXPR_NUM_THREADS": "2"}
            log = args.directory / f"{name}.worker.log"
            if log.exists():
                raise ValueError("A prior worker log exists; preserve the failed attempt and choose a new --directory.")
            sampled_peak, timed_out = 0, False
            with log.open("x") as handle:
                child = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=handle, stderr=subprocess.STDOUT)
                run.update(benchmark_pid=child.pid, worker_log=str(log))
                atomic_json(audit_path, run)
                try:
                    while child.poll() is None:
                        sampled_peak = max(sampled_peak, process_rss(child.pid))
                        if time.monotonic() - started > args.timeout_seconds:
                            timed_out = True
                            terminate_owned(child)
                            break
                        time.sleep(1)
                finally:
                    terminate_owned(child)
                    if child.returncode:
                        # This runner's one child is reaped; these exact
                        # attempt-name files are now disposable, even when
                        # interrupted during polling.
                        cleaned = []
                        for partial in args.directory.glob(f".{output.stem}.partial-*.mp4"):
                            if partial.is_file() and not partial.is_symlink():
                                cleaned.append(str(partial))
                                partial.unlink()
                        run["task_owned_partial_files_removed_after_child_exit"] = cleaned
                run.update(benchmark_returncode=child.returncode, sampled_peak_worker_rss_bytes=sampled_peak,
                           rss_sampling_interval_seconds=1, timed_out=timed_out)
            if child.returncode or timed_out:
                raise ValueError(f"Stress benchmark worker failed (exit={child.returncode}, timeout={timed_out}); inspect worker log/failure receipt.")
            benchmark = json.loads(receipt_path.read_text())
        if (benchmark["source_sha256"] != lock["fixture_sha256"] or benchmark["output_sha256"] != file_hash(output) or
                benchmark.get("preview_seconds") is not None or not benchmark.get("original_unchanged")):
            raise ValueError("Complete full-export benchmark receipt does not match source/output bytes.")
        before = video_facts(source, (WIDTH, HEIGHT))
        after = video_facts(output, (WIDTH * SCALE, HEIGHT * SCALE))
        checks = {"four_frames_decoded": before["frames"] == after["frames"] == 4,
                  "rational_presentation_pts_identical": before["presentation_pts"] == after["presentation_pts"],
                  "final_video_endpoint_identical": before["final_video_endpoint"] == after["final_video_endpoint"],
                  "container_start_and_duration_identical": all(before[key] == after[key] for key in ("container_start_us", "container_duration_us")),
                  "sample_aspect_ratio_identical": before["sample_aspect_ratio"] == after["sample_aspect_ratio"],
                  "explicit_bt709_limited_tags": before["color"]["resolved_output_tags"] == after["color"]["resolved_output_tags"] == SPEC.output_tags,
                  "source_unchanged": file_hash(source) == lock["fixture_sha256"], "app_source_unchanged": source_snapshot() == source_tree,
                  "engine_validation_passed": all(benchmark["validation"].get(key) for key in ("decoded", "timing_preserved", "audio_bitstream_preserved"))}
        audio = compare_audio(source, output)
        checks["independent_decoded_pcm_and_timing_identical"] = audio["passed"] and len(audio["source_audio"]) == 1
        run.update(benchmark_receipt=str(receipt_path), output_sha256=benchmark["output_sha256"], output_bytes=output.stat().st_size,
                   benchmark_wall_seconds_including_model_load=benchmark["wall_seconds_including_model_load"],
                   peak_worker_rss_bytes=benchmark["peak_process_rss_bytes"], performance_method=benchmark["performance_method"],
                   model=benchmark["model"], source_video=before, output_video=after, decoded_audio=audio, checks=checks)
        if not all(checks.values()):
            raise ValueError("Independent stress export validation failed; inspect checks and decoded_audio.")
        crop_directory = args.directory / f"{name}-crops"
        if reused and audit_path.exists() and crop_directory.exists():
            run["crop_inspection"] = {"directory": str(crop_directory), "note": "Existing crops retained; no visual quality claim."}
        else:
            run["crop_inspection"] = pixel_crops(output, crop_directory)
        run["status"] = "passed"
    except KeyboardInterrupt:
        run.update(status="cancelled", error="KeyboardInterrupt; the owned benchmark child was stopped and reaped.")
        raise
    except Exception as exc:
        run.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        try:
            run["source_sha256_after"] = file_hash(source)
            run["source_unchanged_after"] = run["source_sha256_after"] == lock["fixture_sha256"]
            if not run["source_unchanged_after"]:
                run.update(status="failed", error="Source hash changed; retained output is not accepted.")
        except OSError as exc:
            run.update(status="failed", error=f"Cannot recheck unchanged source: {exc}")
        run.update(finished_at_utc=now(), validation_wall_seconds=time.monotonic() - started,
                   resources_after=resources(), validator_peak_process_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024),
                   validator_rss_method="Cumulative supervisor-process ru_maxrss, distinct from the fresh per-export benchmark child's true peak RSS.")
        atomic_json(audit_path, run)
    print(json.dumps({"model": family, "preset": preset, "status": run["status"], "receipt": str(audit_path), "error": run.get("error")}), flush=True)
    return run


@contextmanager
def serial_lock(directory):
    import fcntl
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".stress.lock").open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another stress runner owns this directory. Do not start a concurrent worker.") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true", help="Prepare-only (also the safe default).")
    mode.add_argument("--worker", action="store_true", help="Explicitly run one real 1080p -> 4x export.")
    mode.add_argument("--matrix", action="store_true", help="Explicitly run both families/presets, one worker at a time.")
    parser.add_argument("--fixture-dir", type=Path, default=ROOT.parent / "fixtures/stress")
    parser.add_argument("--directory", type=Path, default=ROOT.parent / "evidence/stress")
    parser.add_argument("--model", choices=FAMILIES, help="Required with --worker.")
    parser.add_argument("--preset", choices=PRESETS, help="Required with --worker.")
    parser.add_argument("--timeout-seconds", type=int, default=7200, help="Per actual export, including model load; default 7200, maximum 14400.")
    args = parser.parse_args()
    args.fixture_dir, args.directory = args.fixture_dir.expanduser().resolve(), args.directory.expanduser().resolve()
    for candidate in (args.fixture_dir, args.directory):
        for protected in (ROOT / "models", ROOT.parent / "fixtures/frozen"):
            if candidate == protected or protected in candidate.parents:
                parser.error("Stress artifacts must stay outside the model pack and frozen quality fixture directories")
    if args.worker and (not args.model or not args.preset):
        parser.error("--worker requires --model and --preset")
    if not args.worker and (args.model or args.preset):
        parser.error("--model/--preset are only for --worker; --matrix runs all four combinations")
    if not 1 <= args.timeout_seconds <= 14400:
        parser.error("--timeout-seconds must be between 1 and 14400")
    try:
        with serial_lock(args.directory):
            source, lock = prepare(args)
            if not (args.worker or args.matrix):
                print(json.dumps({"status": "prepared-only", "source": str(source), "lock": str(args.fixture_dir / "lock.json"),
                                  "report": str(args.directory / "preparation.json"), "large_exports_started": False}), flush=True)
                return 0
            jobs = [(args.model, args.preset)] if args.worker else [(family, preset) for family in FAMILIES for preset in PRESETS]
            runs = []
            for family, preset in jobs:
                runs.append(worker(args, source, lock, family, preset))
                atomic_json(args.directory / "matrix.json", {"updated_at_utc": now(), "argv": [sys.executable, *sys.argv],
                            "fixture_lock": str(args.fixture_dir / "lock.json"), "serial_worker_count": 1, "threads_per_worker": 2,
                            "requested_runs": len(jobs), "completed_runs": len(runs), "runs": runs,
                            "passed": len(runs) == len(jobs) and all(run["status"] == "passed" for run in runs)})
            return int(any(run["status"] != "passed" for run in runs))
    except KeyboardInterrupt:
        print(json.dumps({"status": "cancelled", "error": "Interrupted; owned child stopped and reaped."}), file=sys.stderr, flush=True)
        return 130
    except (OSError, ValueError, KeyError, av.FFmpegError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

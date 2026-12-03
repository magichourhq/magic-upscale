#!/usr/bin/env python3
"""Create labeled comparisons and anonymous crops from verified local exports.

Only completed benchmark receipts with matching source/output hashes qualify.
This script performs no inference, downloads, Topaz substitution or quality
scoring. It streams one comparison at a time with two decoder/encoder threads.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace

import av
from av.video.reformatter import VideoReformatter
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from magic_upscale.media import _Audio, _Timeline, _validate_export  # noqa: E402
from magic_upscale.color import apply_output_color, frame_to_rgb, resolve_color, rgb_to_yuv420  # noqa: E402

HEADER, FOOTER, GAP = 72, 40, 8
CROPS = {
    "cgi-face": (72, 24, 176, 120),
    "compressed-phone": (24, 120, 184, 248),
    "synthetic-product-text": (140, 56, 244, 180),
}


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def atomic_json(path: Path, value: dict, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".json-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(value, handle, indent=2)
            handle.write("\n")
        if private:
            os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def font(size: int):
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "/System/Library/Fonts/Supplemental/Arial.ttf"):
        if Path(path).is_file():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default(size=size)


def text(draw, xy, value, width, size=14, lines=3):
    selected = font(size)
    words, current, output = value.split(), "", []
    for word in words:
        proposal = f"{current} {word}".strip()
        if current and draw.textbbox((0, 0), proposal, font=selected)[2] > width:
            output.append(current)
            current = word
        else:
            current = proposal
    if current:
        output.append(current)
    for index, line in enumerate(output[:lines]):
        draw.text((xy[0], xy[1] + index * (size + 4)), line, font=selected, fill=(238, 241, 245))


def moment(frame) -> Fraction:
    if frame.pts is None or frame.time_base is None:
        raise ValueError("A comparison frame has no presentation timestamp.")
    return frame.pts * Fraction(frame.time_base)


def crop_box(fixture_id, width, height):
    box = CROPS.get(fixture_id, (width // 4, height // 4, width * 3 // 4, height * 3 // 4))
    if not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height):
        raise ValueError(f"Frozen crop no longer fits {fixture_id}: {box} in {width}x{height}")
    return box


def capture_indices(count):
    return sorted({max(0, min(count - 1, round((count - 1) * part))) for part in (0.2, 0.5, 0.8)})


def crop_pixels(image, box, scale):
    return image.crop(tuple(value * scale for value in box))


def make_panel(images, labels, footer, size=14):
    width, height = images[0].size
    if any(image.size != (width, height) for image in images):
        raise ValueError("Comparison crop dimensions do not match.")
    panel = Image.new("RGB", (len(images) * width + (len(images) - 1) * GAP, height + HEADER + FOOTER), (17, 21, 27))
    draw = ImageDraw.Draw(panel)
    for index, (image, label) in enumerate(zip(images, labels)):
        x = index * (width + GAP)
        panel.paste(image, (x, HEADER))
        text(draw, (x + 8, 8), label, width - 16, size=size)
    text(draw, (8, height + HEADER + 6), footer, panel.width - 16, size=11, lines=2)
    return panel


def completed_candidates(fixtures, benchmarks):
    candidates, skipped = [], []
    for path in sorted(benchmarks.glob("*.mp4.receipt.json")):
        try:
            receipt = json.loads(path.read_text())
            source, output = Path(receipt["source"]), Path(receipt["destination"])
            fixture = fixtures.get(source.stem)
            if fixture is None or source.resolve() != fixture["source"].resolve():
                raise ValueError("Receipt source is not one of the frozen fixtures.")
            if receipt.get("preview_seconds") is not None:
                raise ValueError("Preview receipts do not qualify as complete benchmark outputs.")
            if not all(receipt.get("validation", {}).get(key) for key in
                       ("decoded", "timing_preserved", "audio_bitstream_preserved")):
                raise ValueError("The export has no complete decoding/timing/audio validation.")
            if not receipt.get("original_unchanged"):
                raise ValueError("The export does not record original-byte preservation.")
            if not output.is_file() or sha256(output) != receipt["output_sha256"]:
                raise ValueError("Output is missing or its checksum differs from its completed receipt.")
            if sha256(source) != fixture["sha256"] or fixture["sha256"] != receipt["source_sha256"]:
                raise ValueError("Source checksum differs from the frozen fixture or completed receipt.")
            candidates.append({"receipt": receipt, "receipt_path": path, "fixture": fixture, "output": output})
        except (KeyError, OSError, ValueError) as exc:
            skipped.append({"receipt": str(path), "reason": str(exc)})
    # A progress file is explicitly not a successful completion receipt.
    for path in sorted(benchmarks.glob("*.mp4.progress.json")):
        target = Path(str(path).removesuffix(".progress.json"))
        if not Path(str(target) + ".receipt.json").is_file():
            skipped.append({"output": str(target), "reason": "Incomplete: no completed benchmark receipt."})
    return candidates, skipped


def labeled_comparison(candidate, directory, replace=False):
    saved = candidate["receipt"]
    fixture = candidate["fixture"]
    source, neural = fixture["source"], candidate["output"]
    name = neural.stem
    scale = int(saved["settings"]["scale"])
    width, height = int(saved["width"]), int(saved["height"])
    expected_box = crop_box(fixture["id"], width // scale, height // scale)
    video_path = directory / f"{name}-side-by-side.mp4"
    receipt_path = directory / f"{name}-comparison.json"
    recipe = {"source_sha256": saved["source_sha256"], "candidate_sha256": saved["output_sha256"],
              "script_sha256": sha256(Path(__file__)), "requested_scale": scale,
              "source_crop_box_xyxy": list(expected_box)}
    if receipt_path.exists() and video_path.exists() and not replace:
        existing = json.loads(receipt_path.read_text())
        files = [Path(item["path"]) for item in existing["files"]]
        if existing["recipe"] == recipe and all(p.exists() and sha256(p) == item["sha256"] for p, item in zip(files, existing["files"])):
            return existing
        raise ValueError(f"Existing comparison does not match this recipe. Use --replace to regenerate task-owned comparison: {video_path}")
    if video_path.exists() and not replace:
        raise ValueError(f"Unverified comparison already exists: {video_path}. Use --replace to regenerate it.")
    indices = capture_indices(int(saved["frames"]))
    label = f"{saved['model']['name']} | {saved['settings']['preset']} | requested {scale}x"
    temporary = None
    crops = []
    timeline = _Timeline(presentation=True)
    with ExitStack() as stack:
        inp = stack.enter_context(av.open(str(source)))
        other = stack.enter_context(av.open(str(neural)))
        first_stream, other_stream = inp.streams.video[0], other.streams.video[0]
        first_stream.codec_context.thread_count = other_stream.codec_context.thread_count = 2
        sar = Fraction(first_stream.sample_aspect_ratio or 1)
        box = crop_box(fixture["id"], first_stream.width, first_stream.height)
        if (width, height) != (first_stream.width * scale, first_stream.height * scale):
            raise ValueError("Completed candidate raster does not match its requested scale.")
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{name}-", suffix=".mp4", dir=directory)
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with av.open(str(temporary), "w", format="mp4", options={"movflags": "+faststart", "avoid_negative_ts": "disabled"}) as out:
                out.metadata["title"] = "Magic Upscale comparison; source audio copied; no Topaz output"
                video = out.add_stream("libx264", rate=first_stream.average_rate or first_stream.guessed_rate or 24)
                video.width, video.height = 2 * width + GAP, height + HEADER + FOOTER
                video.pix_fmt = "yuv420p"
                video.time_base = video.codec_context.time_base = first_stream.time_base
                video.codec_context.sample_aspect_ratio = sar
                video.codec_context.thread_count = 2
                video.options = {"preset": "veryfast", "crf": "14", "bf": "0", "tune": "zerolatency"}
                comparison_color = resolve_color(SimpleNamespace(colorspace=1, color_range=1, color_primaries=1, color_trc=1))
                apply_output_color(video.codec_context, comparison_color)
                source_rgb_decoder, candidate_rgb_decoder, comparison_yuv_encoder = (VideoReformatter() for _ in range(3))
                audio_out = {s.index: out.add_stream_from_template(s) for s in inp.streams.audio}
                audio = {s.index: _Audio(s) for s in inp.streams.audio}
                frames = iter(other.decode(other_stream))
                durations = {}
                count = 0

                def mux(packet):
                    duration = durations.pop(packet.pts * packet.time_base)
                    units = duration / packet.time_base
                    if units.denominator != 1:
                        raise ValueError("Comparison encoder cannot preserve an exact frame duration.")
                    packet.duration = int(units)
                    out.mux(packet)

                for packet in inp.demux():
                    if packet.stream.type == "video":
                        for frame in packet.decode():
                            comparison_frame = next(frames, None)
                            if comparison_frame is None or moment(frame) != moment(comparison_frame):
                                raise ValueError(f"Exact presentation alignment failed at source frame {count}.")
                            if (comparison_frame.width, comparison_frame.height) != (width, height):
                                raise ValueError("Candidate dimensions differ from its completed receipt.")
                            baseline = Image.fromarray(frame_to_rgb(frame, first_stream.codec_context, reformatter=source_rgb_decoder)).resize((width, height), Image.Resampling.LANCZOS)
                            actual = Image.fromarray(frame_to_rgb(comparison_frame, other_stream.codec_context, reformatter=candidate_rgb_decoder))
                            stamp = moment(frame)
                            footer = f"Audio: frozen source, copied. Exact PTS alignment. No Topaz output. t={float(stamp):.6f}s"
                            panel = make_panel([baseline, actual], [f"Source + Lanczos {scale}x", label], footer)
                            if count in indices:
                                crop_path = directory / f"{name}-frame-{count:06d}-crop.png"
                                crop_panel = make_panel([crop_pixels(baseline, box, scale), crop_pixels(actual, box, scale)],
                                                        [f"Source + Lanczos {scale}x", label],
                                                        f"1 output pixel per image pixel. Source crop {box}. Frame {count}, PTS {stamp}.", size=12)
                                crop_panel.save(crop_path)
                                crops.append({"path": str(crop_path), "sha256": sha256(crop_path),
                                              "frame_index": count, "pts": str(stamp), "source_crop_box_xyxy": list(box)})
                            rendered = rgb_to_yuv420(np.asarray(panel), comparison_color, comparison_yuv_encoder)
                            rendered.pts, rendered.time_base, rendered.duration = frame.pts, frame.time_base, frame.duration
                            timeline.add(frame.pts, frame.time_base, frame.duration)
                            durations[stamp] = frame.duration * frame.time_base
                            for encoded in video.encode(rendered):
                                mux(encoded)
                            count += 1
                    elif packet.stream.type == "audio" and packet.size:
                        audio[packet.stream.index].add(packet)
                        packet.stream = audio_out[packet.stream.index]
                        out.mux(packet)
                if next(frames, None) is not None or count != saved["frames"]:
                    raise ValueError("Candidate/source frame counts differ from the completed receipt.")
                for packet in video.encode(None):
                    mux(packet)
            validation = _validate_export(temporary, timeline, list(audio.values()), None,
                                          (2 * width + GAP, height + HEADER + FOOTER), 2, sar, comparison_color)
            if video_path.exists() and replace:
                os.replace(temporary, video_path)
            else:
                os.link(temporary, video_path)
            result = {"fixture": fixture["id"], "recipe": recipe, "candidate_receipt": str(candidate["receipt_path"]),
                      "comparison_video": str(video_path), "labels": [f"Source + Lanczos {scale}x", label],
                      "comparison_audio": "All audio packets copied from the frozen source, for comparison playback only.",
                      "video_encoding": "Comparison reencoded with libx264 CRF14; PNG crops retain exact decoded candidate pixels.",
                      "comparison_color": comparison_color.receipt(),
                      "validation": validation, "crops": crops, "quality_assessment": "Not performed", "topaz": "Untested; no Topaz output used",
                      "files": [{"path": str(video_path), "sha256": sha256(video_path)}, *crops]}
            atomic_json(receipt_path, result)
            return result
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def anonymous_panels(fixture, nomos, real, directory, seed):
    source = fixture["source"]
    paths = {"source_lanczos": source, "nomos_2x_preserve": nomos["output"], "realesrgan_2x_preserve": real["output"]}
    identities = list(paths)
    local_seed = int.from_bytes(hashlib.sha256(f"{seed}:{fixture['id']}".encode()).digest()[:8], "big")
    random.Random(local_seed).shuffle(identities)
    assignments = dict(zip("ABC", identities))
    indices = capture_indices(int(nomos["receipt"]["frames"]))
    panels = []
    with ExitStack() as stack:
        containers = {key: stack.enter_context(av.open(str(path))) for key, path in paths.items()}
        for container in containers.values():
            container.streams.video[0].codec_context.thread_count = 2
        iterators = {key: iter(container.decode(video=0)) for key, container in containers.items()}
        stream = containers["source_lanczos"].streams.video[0]
        box = crop_box(fixture["id"], stream.width, stream.height)
        width, height = nomos["receipt"]["width"], nomos["receipt"]["height"]
        for index in range(indices[-1] + 1):
            frames = {key: next(iterator, None) for key, iterator in iterators.items()}
            if any(frame is None for frame in frames.values()):
                raise ValueError("A blind comparison ended before the selected frozen frame.")
            timestamp = moment(frames["source_lanczos"])
            if any(moment(frame) != timestamp for frame in frames.values()):
                raise ValueError("A blind crop source is not aligned at the exact presentation timestamp.")
            if index not in indices:
                continue
            images = {key: Image.fromarray(frame_to_rgb(frame, containers[key].streams.video[0].codec_context)) for key, frame in frames.items()}
            images["source_lanczos"] = images["source_lanczos"].resize((width, height), Image.Resampling.LANCZOS)
            if any(image.size != (width, height) for image in images.values()):
                raise ValueError("Blind candidates do not have matched output dimensions.")
            panel = make_panel([crop_pixels(images[assignments[letter]], box, 2) for letter in "ABC"], list("ABC"),
                               f"Frame {index}, PTS {timestamp}. Same source region, 1 image pixel per output pixel. Identities withheld.", size=22)
            path = directory / f"{fixture['id']}-frame-{index:06d}-ABC.png"
            panel.save(path)
            panels.append({"path": str(path), "sha256": sha256(path), "frame_index": index, "pts": str(timestamp)})
    return panels, {"assignments": assignments, "seed": seed,
                    "inputs": {key: {"path": str(path), "sha256": sha256(path)} for key, path in paths.items()},
                    "source_crop_box_xyxy": list(box), "panels": panels}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-root", type=Path, default=ROOT.parent)
    parser.add_argument("--benchmarks", type=Path)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--seed", type=int, default=20261202)
    parser.add_argument("--replace", action="store_true", help="Regenerate only these task-owned comparison outputs.")
    args = parser.parse_args()
    task = args.task_root.resolve()
    benchmarks = args.benchmarks or task / "evidence/benchmarks"
    directory = args.directory or task / "evidence/comparisons"
    directory.mkdir(parents=True, exist_ok=True)
    lock = json.loads((task / "fixtures/fixture-lock.json").read_text())
    fixtures = {f["id"]: {"id": f["id"], "source": task / "fixtures" / f["path"], "sha256": f["sha256"]} for f in lock["fixtures"]}
    candidates, skipped = completed_candidates(fixtures, benchmarks)
    results, errors = [], []
    for candidate in candidates:
        try:
            result = labeled_comparison(candidate, directory, args.replace)
            results.append(result)
            print(json.dumps({"comparison": result["comparison_video"], "frames": result["validation"]["video_timeline"]["count"]}), flush=True)
        except (OSError, ValueError, RuntimeError, av.FFmpegError) as exc:
            errors.append({"candidate": str(candidate["output"]), "error": str(exc)})
    blind_directory = directory / "blind"
    blind_directory.mkdir(exist_ok=True)
    private_directory = directory / "private"
    private_directory.mkdir(exist_ok=True, mode=0o700)
    os.chmod(private_directory, 0o700)
    blind_panels, mappings = [], {}
    for fixture_id, fixture in fixtures.items():
        chosen = {}
        for candidate in candidates:
            receipt = candidate["receipt"]
            if candidate["fixture"]["id"] != fixture_id or receipt["settings"]["scale"] != 2 or receipt["settings"]["preset"] != "Preserve Detail":
                continue
            family = "nomos" if receipt["model"]["id"].startswith("nomos") else "real" if "real-esrgan" in receipt["model"]["id"] else None
            if family:
                chosen[family] = candidate
        if set(chosen) != {"nomos", "real"}:
            skipped.append({"fixture": fixture_id, "reason": "Blind A/B/C panels need completed 2x Preserve Detail outputs from both Nomos and Real-ESRGAN."})
            continue
        try:
            panels, mapping = anonymous_panels(fixture, chosen["nomos"], chosen["real"], blind_directory, args.seed)
            blind_panels.extend(panels)
            mappings[fixture_id] = mapping
        except (OSError, ValueError, av.FFmpegError) as exc:
            errors.append({"fixture": fixture_id, "blind_error": str(exc)})
    atomic_json(private_directory / "blind-mapping.json", {"schema_version": 1, "quality_assessment": "Not performed", "fixtures": mappings}, private=True)
    summary = {"schema_version": 1, "topaz": "Untested. No Topaz output or substitution is present.",
               "quality_assessment": "Not performed. Anonymous panels are prepared for later review.",
               "comparisons": results, "blind_panels": blind_panels,
               "private_mapping": str(private_directory / "blind-mapping.json"), "skipped": skipped, "errors": errors}
    atomic_json(directory / "manifest.json", summary)
    print(json.dumps({"comparisons": len(results), "blind_panels": len(blind_panels), "skipped": len(skipped), "errors": errors}), flush=True)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())

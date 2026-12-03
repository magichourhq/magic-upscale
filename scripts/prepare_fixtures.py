#!/usr/bin/env python3
"""Freeze small public/original regression clips. No customer media or paid API.

Requires an existing FFmpeg/ffprobe and Pillow. This script never installs them.
Source media and results live outside the checkout by default.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import subprocess
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont


REPO = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = REPO.parent / "fixtures"
SOURCES = [
    {
        "id": "phone-rialto-beach",
        "filename": "phone-rialto-beach.webm",
        "url": "https://upload.wikimedia.org/wikipedia/commons/1/15/2018-04-21%2C_Rialto_Beach%2C_Olympic_National_Park.webm",
        "page": "https://commons.wikimedia.org/wiki/File:2018-04-21,_Rialto_Beach,_Olympic_National_Park.webm",
        "sha256": "61d4cbbb44129e07af28508c84cf386527a1f650c71203eac329640b78954ddc",
        "bytes": 2351357,
        "creator": "senapa (Steven Pavlov)",
        "license": "CC-BY-3.0",
        "license_url": "https://creativecommons.org/licenses/by/3.0/",
        "rights_evidence": "Commons per-file license; YouTubeReviewBot confirmed CC licensing on 2020-02-13. File describes capture with iPhone 6.",
        "attribution": "Rialto Beach by senapa (Steven Pavlov), CC BY 3.0. Source: Wikimedia Commons. Changes: trimmed, cropped/scaled and recompressed for this fixture.",
    },
    {
        "id": "sintel-extract",
        "filename": "sintel-extract.ogv",
        "url": "https://upload.wikimedia.org/wikipedia/commons/2/25/Sintel_extract_new.ogv",
        "page": "https://commons.wikimedia.org/wiki/File:Sintel_extract_new.ogv",
        "sha256": "c592697ea7837136904e1e09e4b5aada1e449c95c3b4a660a29c7838c5be3abc",
        "bytes": 6607237,
        "creator": "Blender Foundation / Durian Open Movie Team",
        "license": "CC-BY-3.0",
        "license_url": "https://creativecommons.org/licenses/by/3.0/",
        "rights_evidence": "Commons per-file license reviewed by Magog the Ogre on 2011-10-30; original grant https://durian.blender.org/sharing/.",
        "attribution": "Copyright Blender Foundation, www.sintel.org, CC BY 3.0. Changes: a face close-up was trimmed, scaled and recompressed from Sintel extract new.ogv.",
    },
]
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
FONT_BOLD = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
LABEL_TEXT = ["MAGIC UPSCALE", "LOCAL RESTORE", "SERIES 2048", "NET 250 mL", "LOT MH-1202", "ABC 0O1Il8B"]


def run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, capture_output=True, text=True)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ffmpeg(*args: str) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-threads", "2", "-filter_threads", "2", *map(str, args)]


def acquire(root: Path, offline: bool) -> list[dict]:
    records = []
    for spec in SOURCES:
        path = root / "source" / spec["filename"]
        if not path.exists():
            if offline:
                raise RuntimeError(f"Offline source missing: {path}")
            temporary = path.with_suffix(path.suffix + ".part")
            request = Request(spec["url"], headers={"User-Agent": "MagicUpscaleFixtureFreeze/0.1 (bounded public test fixtures)"})
            try:
                with urlopen(request, timeout=40) as response, temporary.open("wb") as target:
                    count = 0
                    while chunk := response.read(65536):
                        count += len(chunk)
                        if count > spec["bytes"]:
                            raise RuntimeError("Public fixture exceeds frozen byte count")
                        target.write(chunk)
                temporary.rename(path)
            finally:
                temporary.unlink(missing_ok=True)
        if path.stat().st_size != spec["bytes"] or digest(path) != spec["sha256"]:
            raise RuntimeError(f"Public source does not match frozen bytes: {path}")
        records.append({**spec, "path": str(path.relative_to(root)), "metadata": metadata(path)})
    return records


def metadata(path: Path) -> dict:
    base = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]).stdout)
    # Metadata only. Decoded video frames are never written as a frame sequence.
    timeline = json.loads(run([
        "ffprobe", "-v", "error", "-show_frames", "-show_entries",
        "frame=media_type,stream_index,best_effort_timestamp,best_effort_timestamp_time,pkt_duration,pkt_duration_time,nb_samples",
        "-of", "json", str(path),
    ]).stdout)
    base["presentation_frames"] = timeline["frames"]
    base["decoded_video_frame_count"] = sum(f.get("media_type") == "video" for f in timeline["frames"])
    base["decoded_audio_samples_by_stream"] = {}
    for frame in timeline["frames"]:
        if frame.get("media_type") == "audio":
            key = str(frame["stream_index"])
            base["decoded_audio_samples_by_stream"][key] = base["decoded_audio_samples_by_stream"].get(key, 0) + frame.get("nb_samples", 0)
    return base


def contact_sheet(source: Path, destination: Path, interval: int, scale: str, tile: str) -> list[str]:
    vf = f"fps=1/{interval},scale={scale},drawtext=fontfile={FONT}:text=%{{pts}}:fontcolor=yellow:fontsize=12:box=1:boxcolor=black@0.7,tile={tile}:padding=4:margin=4"
    command = ffmpeg("-i", source, "-vf", vf, "-frames:v", "1", "-y", destination)
    run(command)
    return command


def make_product(root: Path) -> dict:
    """Original synthetic moving packshot; pipe frames, retain no raw frames."""
    output = root / "source" / "procedural-product-master.mkv"
    width, height, fps, frames = 768, 432, 24, 96
    command = ffmpeg(
        "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}", "-framerate", str(fps), "-i", "pipe:0",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "ffv1", "-level", "3", "-threads", "2", "-c:a", "pcm_s16le", "-t", "4", "-y", output,
    )
    face = ImageFont.truetype(str(FONT), 14)
    small = ImageFont.truetype(str(FONT), 12)
    bold = ImageFont.truetype(str(FONT_BOLD), 18)
    package = Image.new("RGBA", (280, 330), (0, 0, 0, 0))
    d = ImageDraw.Draw(package)
    d.rounded_rectangle((43, 26, 237, 316), radius=24, fill="#173c4b", outline="#84b3ba", width=3)
    d.rounded_rectangle((64, 8, 216, 48), radius=10, fill="#102d39", outline="#93b5be", width=3)
    d.rounded_rectangle((52, 65, 228, 282), radius=8, fill="#f7f5e9", outline="#c8c5b9", width=2)
    for text, y, font, fill in [
        (LABEL_TEXT[0], 87, bold, "#132c38"),
        (LABEL_TEXT[1], 121, face, "#132c38"),
        (LABEL_TEXT[2], 151, face, "#132c38"),
        (LABEL_TEXT[3], 185, face, "#132c38"),
        (LABEL_TEXT[4], 219, small, "#132c38"),
        (LABEL_TEXT[5], 244, small, "#132c38"),
    ]:
        d.text((140, y), text, anchor="mm", font=font, fill=fill)
    # Fine edges make temporal loss/halos visible independently of the text.
    for x in range(78, 205, 5):
        d.line((x, 266, x, 277), fill="#173c4b", width=1 + (x % 2))
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for index in range(frames):
            image = Image.new("RGB", (width, height), "#10202d")
            draw = ImageDraw.Draw(image)
            for y in range(height):
                tone = int(25 + y * 0.08)
                draw.line((0, y, width, y), fill=(tone, tone + 8, tone + 13))
            draw.ellipse((238, 365, 545, 413), fill="#11191f")
            phase = index / fps
            x = round(244 + 22 * math.sin(phase * 0.8))
            y = round(58 + 4 * math.cos(phase))
            image.paste(package, (x, y), package)
            process.stdin.write(image.tobytes())
        process.stdin.close()
        error = process.stderr.read().decode()
        if process.wait() != 0:
            raise RuntimeError(error)
    except BaseException:
        process.kill()
        process.wait()
        raise
    return {
        "id": "procedural-product-master",
        "filename": output.name,
        "path": str(output.relative_to(root)),
        "sha256": digest(output),
        "bytes": output.stat().st_size,
        "creator": "Original graphics, label and motion created locally for Magic Upscale",
        "license": "CC0-1.0",
        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "rights_evidence": "Original procedural geometry, colors, label copy, movement and sine tone. No third-party photographs, video, logos, customer media or paid APIs.",
        "font": {"name": "DejaVu Sans", "render_only_system_path": str(FONT), "license_url": "https://dejavu-fonts.github.io/License.html", "font_files_distributed": False},
        "ground_truth_text": LABEL_TEXT,
        "generation": {"code": "scripts/prepare_fixtures.py:make_product", "seed": "deterministic; no random generator", "width": width, "height": height, "fps": fps, "frames": frames, "ffmpeg_command": command},
        "metadata": metadata(output),
    }


def freeze(root: Path, source_id: str, source_name: str, name: str, start: str, duration: str, vf: str, crf: str, win: str, limitations: list[str]) -> dict:
    source = root / "source" / source_name
    output = root / "frozen" / name
    command = ffmpeg(
        "-ss", start, "-i", source, "-t", duration,
        "-map", "0:v:0", "-map", "0:a?", "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", crf,
        "-threads", "2", "-pix_fmt", "yuv420p", "-fps_mode", "passthrough", "-video_track_timescale", "1000000",
        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-map_metadata", "-1", "-y", output,
    )
    run(command)
    details = metadata(output)
    check = ffmpeg("-i", output, "-f", "null", "-")
    run(check)
    return {
        "id": Path(name).stem,
        "path": str(output.relative_to(root)),
        "sha256": digest(output),
        "bytes": output.stat().st_size,
        "source_id": source_id,
        "source_sha256": digest(source),
        "transform": {"start_seconds": start, "duration_limit_seconds": duration, "ffmpeg_command": command, "audio": "Source Vorbis/PCM converted to AAC for MP4; this is disclosed fixture preparation, not app preservation evidence.", "timing": "Trim normalizes the selected interval to a new fixture timeline. Passthrough frame timing is requested; exact resulting PTS are recorded below. No explicit FPS conversion."},
        "primary_win": win,
        "limitations": limitations,
        "metadata": details,
        "decode_check": {"command": check, "exit_code": 0},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--offline", action="store_true", help="Only use already verified public sources; never fetch")
    parser.add_argument("--inspect-only", action="store_true", help="Prepare contact sheets without frozen clips")
    args = parser.parse_args()
    root = args.root.resolve()
    for subdirectory in ["source", "frozen"]:
        (root / subdirectory).mkdir(parents=True, exist_ok=True)
    evidence = root.parent / "evidence" / "fixtures"
    evidence.mkdir(parents=True, exist_ok=True)
    sources = acquire(root, args.offline)
    sheets = [
        contact_sheet(root / "source/sintel-extract.ogv", evidence / "sintel-contact-sheet.png", 2, "256:144", "8x6"),
        contact_sheet(root / "source/phone-rialto-beach.webm", evidence / "phone-contact-sheet.png", 2, "108:192", "8x1"),
    ]
    if args.inspect_only:
        print(json.dumps({"contact_sheets": [str(evidence / "sintel-contact-sheet.png"), str(evidence / "phone-contact-sheet.png")], "commands": sheets}, indent=2))
        return
    sources.append(make_product(root))
    frozen = [
        freeze(root, SOURCES[0]["id"], SOURCES[0]["filename"], "compressed-phone.mp4", "4", "4", "scale=-2:384:flags=lanczos,crop=216:384", "31", "Less visible flicker/compression damage in the moving sea while preserving rock edges; no invented texture or cadence/audio regression.", ["Already reencoded by Commons from the public phone recording; not the original camera container or VFR/rotation test."]),
        freeze(root, SOURCES[1]["id"], SOURCES[1]["filename"], "cgi-face.mp4", "15", "3", "scale=256:144:flags=lanczos", "27", "Preserve eye geometry, expression, mouth shape and temporal consistency; invented facial features fail.", ["CGI animation substitute, not a generative-AI face or photographic identity benchmark."]),
        freeze(root, "procedural-product-master", "procedural-product-master.mkv", "synthetic-product-text.mp4", "0", "4", "scale=384:216:flags=lanczos", "29", "Preserve the exact ground-truth label characters and fine edges during motion; invented/substituted/merged glyphs fail.", ["Synthetic planar graphic packshot, not real product footage, reflectance, lens blur or camera-motion evidence."]),
    ]
    for item in frozen:
        source = root / item["path"]
        image_path = evidence / f"{item['id']}-first-frame.png"
        run(ffmpeg("-i", source, "-frames:v", "1", "-y", image_path))
        item["first_frame_evidence"] = str(image_path.relative_to(root.parent))
    lock = {
        "schema_version": 1,
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "Small offline restoration/upscaling regression set. No direct Topaz outputs or parity claim.",
        "source_hash_policy": "Public source bytes are verified against pinned SHA-256 values before any transformation. Source and derived bytes remain separate.",
        "versions": {name: run([name, "-version"]).stdout.splitlines()[0] for name in ["ffmpeg", "ffprobe"]},
        "generator_sha256": digest(Path(__file__)),
        "selection_evidence": {"sintel": "Both overview and 0.5-second detail contact sheets were visually inspected. Source seconds 15–18 select a continuous close-up of the CGI face, excluding the preceding cut from another character. Detail sheet: evidence/fixtures/face-selection-contact-sheet.png.", "phone": "Contact sheet visually inspected before selecting source seconds 4–8, with waves, foam and static rock edges.", "contact_sheet_commands": sheets},
        "sources": sources,
        "fixtures": frozen,
        "untested": ["Actual Topaz capture/outputs and matched-setting performance", "Apple Silicon performance", "Photographic or generative-AI face restoration", "Real product footage with small text", "Original phone-camera VFR, rotation/HDR and multi-audio handling"],
        "scoring": {"comparison": "Blind anonymous A/B where a rater is available; record evaluator, order, tie/failure and source-aware findings.", "guardrails": "No win if output fails decoding, audio/timing, identity/character preservation or introduces material invented detail.", "secondary_win": "Time to usable output only after correctness/fidelity checks. Record processing runtime and peak memory separately."},
    }
    (root / "fixture-lock.json").write_text(json.dumps(lock, indent=2) + "\n")
    print(json.dumps({"lock": str(root / "fixture-lock.json"), "fixtures": [{"id": f["id"], "sha256": f["sha256"], "bytes": f["bytes"], "frames": f["metadata"]["decoded_video_frame_count"]} for f in frozen]}, indent=2))


if __name__ == "__main__":
    main()

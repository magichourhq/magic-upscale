#!/usr/bin/env python3
"""One bounded native-resolution endurance export after the fixed matrix.

This is a one-off test, not a schedule or a loop to manufacture elapsed time.
The input is a longer native-raster segment of the same licensed iPhone source.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT.parent


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--matrix", type=Path, default=BASE / "evidence/benchmarks-color-fixed/matrix.json")
    p.add_argument("--wait-unit", default="magic-upscale-benchmark-fixed.service")
    p.add_argument("--prepare-only", action="store_true")
    a = p.parse_args()
    folder = BASE / "fixtures/endurance"
    folder.mkdir(parents=True, exist_ok=True)
    source = BASE / "fixtures/source/phone-rialto-beach.webm"
    if digest(source) != "61d4cbbb44129e07af28508c84cf386527a1f650c71203eac329640b78954ddc":
        raise RuntimeError("The public source no longer matches the frozen rights/source identity")
    target = folder / "native-phone-10s.mp4"
    lock = folder / "lock.json"
    if target.exists():
        if not lock.exists() or json.loads(lock.read_text())["sha256"] != digest(target):
            raise RuntimeError("An existing endurance file has no matching receipt; preserve and inspect it")
    else:
        command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-threads", "2", "-filter_threads", "2", "-ss", "4", "-i", str(source), "-t", "10", "-map", "0:v:0", "-map", "0:a:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-threads", "2", "-c:a", "aac", "-b:a", "96k", "-fps_mode", "passthrough", "-video_track_timescale", "1000000", "-n", str(target)]
        subprocess.run(command, check=True, timeout=120)
        probe = subprocess.check_output(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(target)])
        lock.write_text(json.dumps({"created_at_utc":datetime.now(timezone.utc).isoformat(),"source_sha256":digest(source),"source":str(source),"sha256":digest(target),"bytes":target.stat().st_size,"transform_argv":command,"probe":json.loads(probe),"rights":"senapa (Steven Pavlov), Rialto Beach, CC BY3.0. https://commons.wikimedia.org/wiki/File:2018-04-21,_Rialto_Beach,_Olympic_National_Park.webm . Changes: seconds4–14 at native raster, AAC/H264 test preparation.","role":"Additional native-resolution sustained export test. Does not replace or alter the original three fixed benchmark fixtures."},indent=2)+"\n")
    print(json.dumps({"endurance_fixture":str(target),"sha256":digest(target)}),flush=True)
    if a.prepare_only:
        return 0
    wait_started = time.monotonic()
    while True:
        status = subprocess.run(["systemctl", "--user", "is-active", "--quiet", a.wait_unit])
        if status.returncode != 0:
            break
        if time.monotonic() - wait_started > 9 * 3600:
            raise RuntimeError("Fixed-matrix supervisor exceeded bounded wait; no endurance export started")
        time.sleep(30)
    matrix = json.loads(a.matrix.read_text())
    if len(matrix["runs"]) != 24 or any(run["status"] != "passed" for run in matrix["runs"]):
        raise RuntimeError("The complete fixed matrix did not pass. Repair it before starting endurance validation")
    output_dir = BASE / "evidence/endurance"
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "native-phone-realesrgan-2x-preserve-detail.mp4"
    if output.exists():
        raise RuntimeError("Endurance output already exists. Reconcile its receipt before any retry")
    command = [sys.executable,str(ROOT/"scripts/benchmark.py"),"--worker","--input",str(target),"--output",str(output),"--model","realesrgan","--scale","2","--preset","Preserve Detail"]
    (output_dir/"intent.json").write_text(json.dumps({"started_at_utc":datetime.now(timezone.utc).isoformat(),"command":command,"fixture_lock_sha256":digest(lock),"matrix_sha256":digest(a.matrix),"purpose":"Native-raster sustained CPU export, memory/timing/audio verification; no Topaz or Apple performance claim."},indent=2)+"\n")
    return subprocess.call(command,cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())

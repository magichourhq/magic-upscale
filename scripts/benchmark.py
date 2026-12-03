#!/usr/bin/env python3
"""Serial, resumable fixed-fixture quality/performance matrix. No downloads."""
from __future__ import annotations
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def worker(args):
    source_digest = hashlib.sha256()
    for path in sorted((ROOT / "magic_upscale").glob("*.py")):
        source_digest.update(path.name.encode())
        source_digest.update(path.read_bytes())
    source_snapshot = source_digest.hexdigest()
    from magic_upscale.model import Model, pack_path
    from magic_upscale.media import Settings, process_video
    started = time.monotonic()
    status = Path(str(args.output) + ".progress.json")
    last = [0.0]
    def progress(info):
        if time.monotonic() - last[0] >= 5 or info["phase"] in ("verifying", "complete"):
            last[0] = time.monotonic()
            atomic_json(status, {**info, "elapsed_seconds": time.monotonic() - started, "pid": os.getpid()})
    try:
        model = Model(pack_path(args.model, args.scale), "cpu", 2)
        result = process_video(args.input, args.output, Settings(scale=args.scale, preset=args.preset, threads=2), model, threading.Event(), progress)
        result.update(model=model.receipt(), source_tree_sha256=source_snapshot, wall_seconds_including_model_load=time.monotonic()-started,
                      peak_process_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024),
                      performance_method="One subprocess per run; resource.ru_maxrss includes Python/runtime/model/codec. Serial worker, two inference threads. Shared host load is uncontrolled.",
                      topaz_comparison="untested", quality_superiority="not established")
        atomic_json(Path(str(args.output) + ".receipt.json"), result)
        return 0
    except Exception as exc:
        atomic_json(Path(str(args.output) + ".failure.json"), {"error": str(exc), "elapsed_seconds": time.monotonic()-started, "input":str(args.input)})
        return 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--fixtures", type=Path, default=ROOT.parent / "fixtures/frozen")
    p.add_argument("--directory", type=Path, default=ROOT.parent / "evidence/benchmarks")
    p.add_argument("--models", default="nomos,realesrgan")
    p.add_argument("--scales", default="2,4")
    p.add_argument("--presets", default="Preserve Detail,Clean Compression")
    p.add_argument("--worker", action="store_true")
    p.add_argument("--input", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--model")
    p.add_argument("--scale", type=int)
    p.add_argument("--preset")
    a = p.parse_args()
    if a.worker:
        return worker(a)
    a.directory.mkdir(parents=True, exist_ok=True)
    fixtures = sorted(a.fixtures.glob("*.mp4"))
    if not fixtures:
        p.error("No frozen MP4 fixtures found")
    jobs = list(itertools.product(fixtures, a.models.split(","), map(int, a.scales.split(",")), a.presets.split(",")))
    results = []
    for i, (fixture, model, scale, preset) in enumerate(jobs, 1):
        target = a.directory / f"{fixture.stem}-{model}-{scale}x-{preset.lower().replace(' ','-')}.mp4"
        receipt = Path(str(target) + ".receipt.json")
        if receipt.exists() and target.exists():
            saved = json.loads(receipt.read_text())
            with fixture.open("rb") as f:
                source_hash = hashlib.file_digest(f, "sha256").hexdigest()
            with target.open("rb") as f:
                output_hash = hashlib.file_digest(f, "sha256").hexdigest()
            if saved["source_sha256"] != source_hash or saved["output_sha256"] != output_hash:
                raise RuntimeError(f"Existing benchmark receipt no longer matches bytes: {target}")
            code = 0
        else:
            print(json.dumps({"job":i, "total":len(jobs), "fixture":fixture.name, "model":model,"scale":scale,"preset":preset}), flush=True)
            code = subprocess.call([sys.executable, str(Path(__file__).resolve()), "--worker", "--input", str(fixture), "--output", str(target), "--model",model,"--scale",str(scale),"--preset",preset], cwd=ROOT)
        results.append({"fixture":fixture.name,"model":model,"scale":scale,"preset":preset,"status":"passed" if code==0 else "failed","output":str(target),"receipt":str(receipt) if code==0 else str(target)+".failure.json"})
        atomic_json(a.directory / "matrix.json", {"topaz":"untested","runs":results})
        print(json.dumps({"finished":i,"total":len(jobs),"status":results[-1]["status"]}),flush=True)
    return int(any(r["status"] != "passed" for r in results))


if __name__ == "__main__":
    raise SystemExit(main())

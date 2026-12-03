from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Magic Upscale by Magic Hour. Offline video restoration.")
    parser.add_argument("files", nargs="*")
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--doctor", action="store_true", help="Verify offline packs and show local runtime capabilities")
    parser.add_argument("--headless", metavar="INPUT")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--scale", type=int, choices=(2, 4), default=2)
    parser.add_argument("--preset", choices=("Preserve Detail", "Clean Compression"), default="Preserve Detail")
    parser.add_argument("--model", choices=("nomos", "realesrgan"), default="nomos")
    parser.add_argument("--provider", choices=("cpu", "coreml"), default="cpu")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--preview-seconds", type=float)
    parser.add_argument("--ui-smoke-output", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--ui-smoke-screenshot", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.version:
        from . import __version__
        print(f"Magic Upscale {__version__}")
        return 0
    from .model import Model, pack_path, verify_pack, resource_root
    if args.doctor:
        import av
        import onnxruntime as ort
        ort.disable_telemetry_events()
        try:
            packs = [verify_pack(pack_path("nomos", 2)), verify_pack(pack_path("nomos", 4)), verify_pack(pack_path("realesrgan", 4))]
            print(json.dumps({"status": "verified", "platform": sys.platform, "providers": [p for p in ort.get_available_providers() if p in ("CPUExecutionProvider", "CoreMLExecutionProvider")], "onnxruntime": ort.__version__, "pyav": av.__version__, "ffmpeg_libraries": av.library_versions, "models": [{"id": p["id"], "name": p["name"], "license": p["license"]} for p in packs], "network": "No account, API, updater or downloader in application runtime", "resource_root": str(resource_root()), "runtime": {"frozen": bool(getattr(sys,"frozen",False)), "executable": sys.executable, "prefix": sys.prefix, "av_file": av.__file__, "onnxruntime_file": ort.__file__}}, indent=2))
            return 0
        except Exception as exc:
            print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
            return 1
    if args.headless:
        if args.output is None:
            parser.error("--headless requires --output")
        from .media import Settings, process_video
        try:
            model = Model(pack_path(args.model, args.scale), args.provider, args.threads)
            result = process_video(Path(args.headless), args.output,
                Settings(scale=args.scale, preset=args.preset, provider=args.provider, threads=args.threads),
                model, threading.Event(), lambda p: print(json.dumps({"progress": p}), flush=True), args.preview_seconds)
            result["model"] = model.receipt()
            with Path(str(args.output) + ".receipt.json").open("x") as f:
                json.dump(result, f, indent=2)
            print(json.dumps({"result": result}, indent=2))
            return 0
        except Exception as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 1
    from .app import run
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())

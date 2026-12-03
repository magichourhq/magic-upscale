#!/usr/bin/env python3
"""Build on the target OS/architecture. PyInstaller is not a cross-compiler."""
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
sep = ";" if sys.platform == "win32" else ":"
command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--name", "MagicUpscale", "--collect-all", "onnxruntime", "--collect-all", "av", "--exclude-module", "PySide6.QtWebEngineCore", "--exclude-module", "PySide6.QtWebEngineWidgets", "--add-data", f"models{sep}models", "--add-data", f"licenses{sep}licenses", "--add-data", f"LICENSE{sep}.", "--add-data", f"LICENSE-MANIFEST.json{sep}.", "launcher.py"]
if sys.platform == "darwin":
    command.insert(4, "--windowed")
subprocess.run(command, cwd=root, check=True)
if sys.platform.startswith("linux"):
    subprocess.run([sys.executable, "scripts/prune_bundle.py", "--apply", "--bundle", "dist/MagicUpscale"], cwd=root, check=True)
print("Built for", sys.platform, "at", root / "dist")

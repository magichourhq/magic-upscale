"""Checksummed, offline-only ONNX inference with bounded tile memory.

No model downloader, arbitrary Python checkpoint loader or network provider.
The inference graph and external weights must both match the local manifest.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter


def resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    checkout = Path(__file__).resolve().parent.parent
    if (checkout / "models/manifest.json").is_file():
        return checkout
    return Path(sys.prefix) / "share/magic-upscale"


def pack_path(family: str = "nomos", scale: int = 2) -> Path:
    base = resource_root() / "models"
    return base / f"nomos-{scale}x" if family == "nomos" else base


def verify_pack(directory: Path) -> dict:
    directory = Path(directory).resolve()
    try:
        manifest = json.loads((directory / "manifest.json").read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"Offline model pack missing or invalid: {directory}. Copy the supplied models folder here. No download was attempted.") from exc
    if not manifest.get("artifacts"):
        raise ValueError("Model manifest contains no checksummed artifacts.")
    names = set()
    for artifact in manifest["artifacts"]:
        name = artifact["filename"]
        if name in ("", ".", "..") or Path(name).name != name or "\\" in name or name in names:
            raise ValueError("Unsafe artifact path in model manifest.")
        names.add(name)
        path = directory / name
        if path.is_symlink() or path.resolve().parent != directory:
            raise ValueError("Model artifacts must be regular files inside the offline pack.")
        if not path.is_file() or path.stat().st_size != artifact["bytes"]:
            raise ValueError(f"Model pack is missing or damaged: {name}. Recopy the original offline pack.")
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if digest != artifact["sha256"]:
            raise ValueError(f"Model checksum failed: {name}. Recopy the original offline pack.")
    if manifest.get("scale") not in (2, 4):
        raise ValueError("Unsupported model scale in offline pack.")
    if manifest["model_filename"] not in names:
        raise ValueError("The inference model must be a checksummed artifact in the offline pack.")
    return manifest


class Model:
    def __init__(self, directory: Path, provider: str = "cpu", threads: int = 2):
        import onnxruntime as ort

        ort.disable_telemetry_events()
        self.directory = Path(directory)
        self.manifest = verify_pack(self.directory)
        available = ort.get_available_providers()
        providers = ["CPUExecutionProvider"]
        if provider == "coreml":
            if "CoreMLExecutionProvider" not in available:
                raise ValueError("Core ML is unavailable in this runtime. Select CPU, or use the native macOS arm64 runtime.")
            providers.insert(0, "CoreMLExecutionProvider")
        elif provider != "cpu":
            raise ValueError("Choose CPU or Core ML. Remote providers are not supported.")
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, min(int(threads), 8))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.log_severity_level = 3
        self.session = ort.InferenceSession(str(self.directory / self.manifest["model_filename"]), sess_options=options, providers=providers)
        self.session.disable_fallback()
        self.input = self.session.get_inputs()[0]
        self.output = self.session.get_outputs()[0]
        self.scale = int(self.manifest["scale"])
        shape = self.input.shape
        self.tile = int(shape[2]) if isinstance(shape[2], int) else 192
        self.halo = min(int(self.manifest.get("halo", 32)), (self.tile - 16) // 2)
        self.core = self.tile - 2 * self.halo

    def receipt(self) -> dict:
        return {"id": self.manifest["id"], "name": self.manifest["name"], "native_scale": self.scale,
                "artifacts": self.manifest["artifacts"], "providers": self.session.get_providers(),
                "tile": self.tile, "halo": self.halo, "onnx_input": self.input.name,
                "preset_note": "Preserve Detail uses the source RGB. Clean Compression adds mild spatial smoothing. Neither preset is a temporal model."}

    def enhance(self, rgb: np.ndarray, preset: str, scale: int, cancel=None) -> np.ndarray:
        if rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] != 3:
            raise ValueError("The model expects RGB uint8 SDR frames.")
        if scale not in (2, 4):
            raise ValueError("Output scale must be 2 or 4.")
        h, w = rgb.shape[:2]
        working_scale = max(scale, self.scale)
        if h * w * working_scale * working_scale > 34_000_000 or max(h, w) * working_scale > 8192:
            raise ValueError("Output or native-model intermediate exceeds the current 34-megapixel / 8192-pixel memory bound. Choose a native 2× model or a smaller input.")
        source = Image.fromarray(rgb)
        if preset == "Clean Compression":
            source = Image.blend(source, source.filter(ImageFilter.GaussianBlur(0.55)), 0.32)
        elif preset != "Preserve Detail":
            raise ValueError("Unknown restoration preset.")
        a = np.asarray(source, dtype=np.float32) / 255.0
        padded = np.pad(a, ((self.halo, self.halo + self.tile), (self.halo, self.halo + self.tile), (0, 0)), mode="reflect" if min(h, w) > 1 else "edge")
        result = np.empty((h * self.scale, w * self.scale, 3), dtype=np.uint8)
        for y in range(0, h, self.core):
            for x in range(0, w, self.core):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Cancelled between inference tiles.")
                tile = np.ascontiguousarray(padded[y:y + self.tile, x:x + self.tile].transpose(2, 0, 1)[None])
                output = self.session.run([self.output.name], {self.input.name: tile})[0]
                if output.shape != (1, 3, self.tile * self.scale, self.tile * self.scale):
                    raise ValueError(f"Unexpected model output shape: {output.shape}")
                if not np.isfinite(output).all():
                    raise ValueError("Model produced invalid pixel values.")
                th, tw = min(self.core, h - y) * self.scale, min(self.core, w - x) * self.scale
                offset = self.halo * self.scale
                pixels = output[0, :, offset:offset + th, offset:offset + tw].transpose(1, 2, 0)
                result[y * self.scale:y * self.scale + th, x * self.scale:x * self.scale + tw] = np.rint(np.clip(pixels, 0, 1) * 255).astype(np.uint8)
        if scale != self.scale:
            result = np.asarray(Image.fromarray(result).resize((w * scale, h * scale), Image.Resampling.LANCZOS))
        return result

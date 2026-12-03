"""Bounded real-weight inference and offline model integrity regressions.

All real inference inputs are at most 224 by 224 pixels and use two CPU
threads. Synthetic patterns have no customer data or external media rights.
"""
import hashlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import numpy as np
import onnxruntime as ort
import pytest

from magic_upscale.model import Model, pack_path, verify_pack


@pytest.fixture(scope="module", params=[("nomos", 2), ("nomos", 4), ("real-esrgan", 4)])
def model(request):
    family, scale = request.param
    return Model(pack_path(family, scale), provider="cpu", threads=2)


def structured_rgb(height=160, width=160):
    y, x = np.indices((height, width))
    a = np.empty((height, width, 3), np.uint8)
    a[..., 0] = ((x // 3 + y // 5) % 2) * 210 + 20
    a[..., 1] = np.clip(32 + x * 180 / max(1, width - 1), 0, 255)
    a[..., 2] = np.clip(220 - y * 180 / max(1, height - 1), 0, 255)
    a[height // 2 - 1:height // 2 + 1, :, :] = 250
    a[:, width // 2 - 1:width // 2 + 1, :] = 5
    return a


def test_actual_models_return_bounded_rgb_and_expose_receipts(model):
    # Include tiny dimensions, irregular dimensions and seeded noise. This
    # exercises padding paths and native/cross-model requested output scales.
    rng = np.random.default_rng(20261202)
    for shape, scale in [((1, 1, 3), 2), ((13, 19, 3), 4), ((23, 17, 3), 2)]:
        rgb = rng.integers(0, 256, shape, dtype=np.uint8)
        result = model.enhance(rgb, "Preserve Detail", scale)
        assert result.shape == (shape[0] * scale, shape[1] * scale, 3)
        assert result.dtype == np.uint8
        assert result.min() >= 0 and result.max() <= 255
    receipt = model.receipt()
    assert receipt["artifacts"]
    assert receipt["native_scale"] in {2, 4}
    assert receipt["providers"] == ["CPUExecutionProvider"]


def test_nomos_tiling_matches_one_inference_with_same_boundaries(model, record_property):
    if not model.manifest["id"].startswith("nomos"):
        pytest.skip("Real-ESRGAN graph has a fixed 128px input; one larger inference is unavailable.")
    rgb = structured_rgb()
    tiled = model.enhance(rgb, "Preserve Detail", model.scale)
    source = rgb.astype(np.float32) / 255.0
    # Match the engine's outer reflect padding. Only internal tile boundaries
    # differ, so this checks context adequacy without confusing image edges.
    halo = model.halo
    padded = np.pad(source, ((halo, halo), (halo, halo), (0, 0)), mode="reflect")
    tensor = np.ascontiguousarray(padded.transpose(2, 0, 1)[None])
    raw = model.session.run([model.output.name], {model.input.name: tensor})[0]
    offset = halo * model.scale
    h, w = rgb.shape[:2]
    raw = raw[0, :, offset:offset + h * model.scale, offset:offset + w * model.scale].transpose(1, 2, 0)
    direct = np.rint(np.clip(raw, 0, 1) * 255).astype(np.uint8)
    difference = np.abs(tiled.astype(np.int16) - direct.astype(np.int16))
    edge = 8 * model.scale
    interior = difference[edge:-edge, edge:-edge]
    seam = model.core * model.scale
    seam_region = difference[edge:-edge, seam - 2 * model.scale:seam + 2 * model.scale]
    max_difference = int(interior.max())
    seam_difference = int(seam_region.max())
    record_property("native_scale", model.scale)
    record_property("halo_input_pixels", halo)
    record_property("interior_max_uint8_difference", max_difference)
    record_property("seam_max_uint8_difference", seam_difference)
    print(f"Nomos {model.scale}x: halo={halo}, interior max={max_difference}/255, seam max={seam_difference}/255")
    # Backend convolution arithmetic can round a value to an adjacent byte.
    # Larger changes indicate insufficient context or a seam construction bug.
    assert max_difference <= 1
    assert seam_difference <= 1


def test_clean_compression_is_a_distinct_deterministic_preset(model):
    rgb = structured_rgb(13, 17)
    detail = model.enhance(rgb, "Preserve Detail", model.scale)
    clean = model.enhance(rgb, "Clean Compression", model.scale)
    repeated = model.enhance(rgb, "Clean Compression", model.scale)
    assert clean.shape == detail.shape
    assert np.array_equal(clean, repeated)
    assert np.any(clean != detail)


def test_cancel_is_checked_before_and_between_real_inference_tiles(model):
    cancel = threading.Event()
    original_session = model.session

    class CountSession:
        calls = 0

        def run(self, *args, **kwargs):
            self.calls += 1
            result = original_session.run(*args, **kwargs)
            cancel.set()
            return result

    wrapper = CountSession()
    model.session = wrapper
    try:
        cancel.set()
        with pytest.raises(InterruptedError, match="Cancelled"):
            model.enhance(structured_rgb(), "Preserve Detail", model.scale, cancel)
        assert wrapper.calls == 0
        cancel.clear()
        with pytest.raises(InterruptedError, match="Cancelled"):
            model.enhance(structured_rgb(), "Preserve Detail", model.scale, cancel)
        assert wrapper.calls == 1
    finally:
        model.session = original_session


def test_bad_inputs_and_memory_bounds_fail_before_inference(model):
    with pytest.raises(ValueError, match="RGB uint8"):
        model.enhance(np.zeros((2, 2, 3), np.float32), "Preserve Detail", 2)
    with pytest.raises(ValueError, match="RGB uint8"):
        model.enhance(np.zeros((2, 2, 4), np.uint8), "Preserve Detail", 2)
    with pytest.raises(ValueError, match="scale"):
        model.enhance(np.zeros((2, 2, 3), np.uint8), "Preserve Detail", 3)
    with pytest.raises(ValueError, match="preset"):
        model.enhance(np.zeros((2, 2, 3), np.uint8), "invented preset", 2)
    # Shape-only objects prove checks execute before allocating an image/tensor.
    for shape in [(4097, 1, 3), (1500, 1500, 3)]:
        shape_only = SimpleNamespace(dtype=np.uint8, ndim=3, shape=shape)
        with pytest.raises(ValueError, match="memory bound"):
            model.enhance(shape_only, "Preserve Detail", 4)


def test_native_intermediate_obeys_memory_bound_when_downsampling(model):
    if model.scale != 4:
        pytest.skip("Native 2x model has no larger intermediate when 2x is requested.")
    # Final 2x is 31.36 MP, but the native 4x allocation would be 125.44 MP.
    # A shape-only value ensures rejection happens before any allocation.
    shape_only = SimpleNamespace(dtype=np.uint8, ndim=3, shape=(2800, 2800, 3))
    with pytest.raises(ValueError, match="memory bound"):
        model.enhance(shape_only, "Preserve Detail", 2)


def small_pack(path):
    path.mkdir(exist_ok=True)
    payload = b"synthetic integrity test, not an inference graph"
    (path / "model.onnx").write_bytes(payload)
    manifest = {"scale": 2, "model_filename": "model.onnx", "artifacts": [
        {"filename": "model.onnx", "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}]}
    (path / "manifest.json").write_text(json.dumps(manifest))
    return manifest


def write_manifest(path, manifest):
    (path / "manifest.json").write_text(json.dumps(manifest))


def test_checksum_corruption_and_missing_artifacts_are_rejected(tmp_path):
    manifest = small_pack(tmp_path)
    assert verify_pack(tmp_path)["scale"] == 2
    payload = (tmp_path / "model.onnx").read_bytes()
    (tmp_path / "model.onnx").write_bytes(b"X" + payload[1:])
    with pytest.raises(ValueError, match="checksum"):
        verify_pack(tmp_path)
    (tmp_path / "model.onnx").unlink()
    with pytest.raises(ValueError, match="missing or damaged"):
        verify_pack(tmp_path)
    manifest["artifacts"] = []
    write_manifest(tmp_path, manifest)
    with pytest.raises(ValueError, match="no checksummed artifacts"):
        verify_pack(tmp_path)


@pytest.mark.parametrize("name", ["../escape.onnx", "/escape.onnx", "..\\escape.onnx", ".", ".."])
def test_artifact_paths_cannot_escape_pack(tmp_path, name):
    manifest = small_pack(tmp_path)
    manifest["artifacts"][0]["filename"] = name
    write_manifest(tmp_path, manifest)
    with pytest.raises(ValueError, match="Unsafe"):
        verify_pack(tmp_path)


def test_model_filename_must_be_a_checked_artifact(tmp_path):
    manifest = small_pack(tmp_path)
    (tmp_path / "unchecked.onnx").write_bytes(b"not checksummed")
    manifest["model_filename"] = "unchecked.onnx"
    write_manifest(tmp_path, manifest)
    with pytest.raises(ValueError, match="checksummed|artifact"):
        verify_pack(tmp_path)


def test_external_artifact_symlink_is_rejected(tmp_path):
    pack = tmp_path / "pack"
    small_pack(pack)
    outside = tmp_path / "outside.onnx"
    (pack / "model.onnx").rename(outside)
    (pack / "model.onnx").symlink_to(outside)
    with pytest.raises(ValueError, match="Unsafe|outside|symlink|regular files inside"):
        verify_pack(pack)


def test_unavailable_coreml_is_an_explicit_error(monkeypatch):
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    with pytest.raises(ValueError, match="Core ML is unavailable"):
        Model(pack_path("nomos", 2), provider="coreml", threads=2)


def test_remote_or_unknown_providers_are_rejected():
    with pytest.raises(ValueError, match="Remote providers are not supported"):
        Model(pack_path("nomos", 2), provider="cloud", threads=2)

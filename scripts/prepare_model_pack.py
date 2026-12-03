#!/usr/bin/env python3
"""Prepare or verify the checked offline model pack. Runtime never calls this tool.

Only --download permits network access. Downloads have pinned SHA-256 and byte
counts; ZIP extraction uses an explicit member allowlist and never extracts paths.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_URL = "https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-onnx-float.zip"
ARCHIVE_SHA256 = "b9201fd659b77335fcd746bde63d30a989c86a6f479744127a7678df806682c5"
ARCHIVE_BYTES = 4541756
REAL_PREFIX = "real_esrgan_general_x4v3-onnx-float/real_esrgan_general_x4v3_onnx/"
HF_REVISION = "2ef2b745d63709b23b2aedb313d1052107b11c70"
NOMOS_TAG_COMMIT = "c664eb51194ec40fc9f4e258f0980681178e85c2"

TEXT_SOURCES = [
    {
        "filename": "licenses/model-real-esrgan-trained-weight-grant.txt",
        "url": f"https://huggingface.co/qualcomm/Real-ESRGAN-General-x4v3/raw/{HF_REVISION}/LICENSE",
        "sha256": "cebd77f6ee5692adb9dbc9e459b6085f68e653b2c7244bfe9324463bf8a19528",
        "bytes": 118,
    },
    {
        "filename": "licenses/model-real-esrgan-bsd-3-clause.txt",
        "url": "https://raw.githubusercontent.com/xinntao/Real-ESRGAN/a4abfb2979a7bbff3f69f58f58ae324608821e27/LICENSE",
        "sha256": "4a699ec4863d96a91fc265948a0c90033f7e8735d515524dcf3444736406e0c2",
        "bytes": 1519,
    },
    {
        "filename": "licenses/model-real-esrgan-qualcomm-card.md",
        "url": f"https://huggingface.co/qualcomm/Real-ESRGAN-General-x4v3/raw/{HF_REVISION}/README.md",
        "sha256": "20d01037c895cc1629af975b281217b958bd0247c08d2ad439a9b896e21c563e",
        "bytes": 15261,
    },
    {
        "filename": "licenses/model-nomos-cc-by-4.0.txt",
        "url": "https://raw.githubusercontent.com/spdx/license-list-data/cc4fe1ac462bd3ad3c81a07234baf7d9541ee871/text/CC-BY-4.0.txt",
        "sha256": "d557539df68e771cc1eedcc91d13f70fca930e508d11eedcafa4b15db49e3744",
        "bytes": 17023,
    },
    {
        "filename": "licenses/model-nomos-span-architecture-apache-2.0.txt",
        "url": "https://raw.githubusercontent.com/hongyuanyu/SPAN/c77a5917759f09e66fbc7124220c5afc5ee221e5/LICENSE.txt",
        "sha256": "5447872f21ddc29dc0dc060d5c885513c01c904e9da9931bba69898a6fb4d415",
        "bytes": 11350,
    },
]

NOMOS_GRANTS = {
    2: (
        "Name: 2xNomosUni_span_multijpg Author: Philip Hofmann Release Date: 13.12.2023 "
        "License: CC BY 4.0 Network: SPAN Scale: 2 Purpose: 2x fast universal upscaler "
        "Iterations: 37'000 epoch: 14 batch_size: 9 HR_size: 512 Dataset: nomosuni "
        "Number of train images: 2989 OTF Training: No Pretrained_Model_G: "
        "2x_span_anime_pretrain.pth Description: 2x span fast universal upscaler pair "
        "trained with jpg degradation (down to 40) and multiscale (down_up, bicubic, "
        "bilinear, box, nearest, lanczos)."
    ),
    4: (
        "Name: 4xNomosUni_span_multijpg Author: Philip Hofmann Release Date: 09.12.2023 "
        "License: CC BY 4.0 Network: SPAN Scale: 4 Purpose: 4x fast universal upscaler "
        "Iterations: 57'000 epoch: 33 batch_size: 9 HR_size: 512 Dataset: nomosuni "
        "Number of train images: 2989 OTF Training: No Pretrained_Model_G: "
        "spanx4_ch48.pth Description: 4x fast universal upscaler pair trained with jpg "
        "degradation (down to 40) and multiscale (down_up, bicubic, bilinear, box, "
        "nearest, lanczos). Slow Pics examples (put otf_weak also in there for "
        "comparison): digital_art ani_bokeh face"
    ),
}


def nomos_source(scale: int) -> dict:
    url = f"https://github.com/Phhofm/models/releases/tag/{scale}xNomosUni_span_multijpg"
    text = (
        f"Source: {url}\nRelease tag commit: {NOMOS_TAG_COMMIT}\n"
        f"Captured: 2026-12-02 UTC\n\n{NOMOS_GRANTS[scale]}\n"
    )
    data = text.encode("utf-8")
    return {
        "filename": f"licenses/model-nomos-{scale}x-weight-grant.txt",
        "url": url,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "text": text,
        "capture_method": "Release body text, HTML removed, whitespace normalized; exact author license declaration retained.",
    }


SOURCES = TEXT_SOURCES + [nomos_source(2), nomos_source(4)]
REAL_ARTIFACTS = [
    {
        "filename": "real-esrgan-general-x4v3.onnx",
        "sha256": "604aa55f73e84ffc2e423289c5e3973478476a67c8bf0b6ac85d8ed1958dd35e",
        "bytes": 165681,
        "archive_member": REAL_PREFIX + "real_esrgan_general_x4v3.onnx",
    },
    {
        "filename": "real_esrgan_general_x4v3.data",
        "sha256": "512d0ec9940c2e9d85d27f2952f12a0b77b7841dc22df4ce9f3ea458bc98f37f",
        "bytes": 4836096,
        "archive_member": REAL_PREFIX + "real_esrgan_general_x4v3.data",
    },
]
NOMOS_ARTIFACTS = {
    2: {"filename": "model.onnx", "sha256": "4c088922fcb40584a95a1b98009e3042a61ada46f237a9e72e8a2ed127832004", "bytes": 1655053},
    4: {"filename": "model.onnx", "sha256": "a435b009109e72c50ce95927dab0a6dde63e594cf57ba5a18ba63da67355698a", "bytes": 1717409},
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_bytes(data: bytes, spec: dict, label: str) -> None:
    if len(data) != spec["bytes"] or digest(data) != spec["sha256"]:
        raise ValueError(f"Checksum/size mismatch for {label}; refusing unverified bytes")


def valid_file(path: Path, spec: dict) -> bool:
    return path.is_file() and path.stat().st_size == spec["bytes"] and digest(path.read_bytes()) == spec["sha256"]


def fetch(url: str, size: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "MagicUpscale-model-pack-preparer/1"})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read(size + 1)
    if len(data) != size:
        raise ValueError(f"Unexpected download size for {url}")
    return data


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".model-pack-", delete=False) as output:
            tmp_path = Path(output.name)
            output.write(data)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def prepare_sources(root: Path) -> None:
    for source in SOURCES:
        path = root / source["filename"]
        if valid_file(path, source):
            continue
        data = source["text"].encode("utf-8") if "text" in source else fetch(source["url"], source["bytes"])
        validate_bytes(data, source, source["filename"])
        atomic_write(path, data)


def prepare_models(root: Path) -> None:
    if not all(valid_file(root / "models" / item["filename"], item) for item in REAL_ARTIFACTS):
        archive_spec = {"bytes": ARCHIVE_BYTES, "sha256": ARCHIVE_SHA256}
        archive = fetch(ARCHIVE_URL, ARCHIVE_BYTES)
        validate_bytes(archive, archive_spec, "Qualcomm ONNX archive")
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            for artifact in REAL_ARTIFACTS:
                # Explicit members only. Archive-provided paths never select a destination.
                entry = bundle.getinfo(artifact["archive_member"])
                if entry.file_size != artifact["bytes"]:
                    raise ValueError("Unexpected ZIP member size")
                data = bundle.read(entry)
                validate_bytes(data, artifact, artifact["filename"])
                atomic_write(root / "models" / artifact["filename"], data)
    for scale, artifact in NOMOS_ARTIFACTS.items():
        path = root / "models" / f"nomos-{scale}x" / artifact["filename"]
        if valid_file(path, artifact):
            continue
        url = f"https://github.com/Phhofm/models/releases/download/{scale}xNomosUni_span_multijpg/{scale}xNomosUni_span_multijpg_fp32_opset17.onnx"
        data = fetch(url, artifact["bytes"])
        validate_bytes(data, artifact, f"Nomos {scale}x ONNX")
        atomic_write(path, data)


def protobuf_fields(data: bytes):
    """Minimal read-only protobuf walker for ONNX graph I/O metadata, no ML deps."""
    position = 0

    def varint():
        nonlocal position
        value, shift = 0, 0
        while True:
            if position >= len(data) or shift > 63:
                raise ValueError("Invalid protobuf varint")
            byte = data[position]
            position += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
            shift += 7

    while position < len(data):
        key = varint()
        field, wire = key >> 3, key & 7
        if wire == 0:
            value = varint()
        elif wire == 2:
            count = varint()
            value = data[position:position + count]
            position += count
            if len(value) != count:
                raise ValueError("Truncated protobuf field")
        elif wire in (1, 5):
            count = 8 if wire == 1 else 4
            value = data[position:position + count]
            position += count
        else:
            raise ValueError(f"Unsupported protobuf wire type {wire}")
        yield field, value


def onnx_io(path: Path) -> dict:
    graph = next(value for field, value in protobuf_fields(path.read_bytes()) if field == 7)
    result = {"inputs": [], "outputs": []}
    for field, value in protobuf_fields(graph):
        if field not in (11, 12):
            continue
        info = dict(protobuf_fields(value))
        tensor = dict(protobuf_fields(dict(protobuf_fields(info[2]))[1]))
        shape = []
        for dimension_field, dimension in protobuf_fields(tensor[2]):
            if dimension_field == 1:
                dim = dict(protobuf_fields(dimension))
                shape.append(dim.get(1, dim.get(2, b"unknown").decode()))
        result["inputs" if field == 11 else "outputs"].append({
            "name": info[1].decode(), "shape": shape, "onnx_element_type": tensor[1],
        })
    return result


def source_records(filenames: list[str]) -> list[dict]:
    return [{key: value for key, value in source.items() if key != "text"}
            for source in SOURCES if source["filename"] in filenames]


def base_manifest(model_id: str, name: str, scale: int, halo: int, model_filename: str) -> dict:
    return {
        "schema_version": 1, "id": model_id, "name": name,
        "scale": scale, "input_size": 128, "halo": halo,
        "model_filename": model_filename, "input_layout": "NCHW",
        "input_color": "RGB", "input_range": [0, 1], "dtype": "float32",
        "temporal": False, "runtime_network_required": False,
        "quality_status": "Candidate baseline; strongest-model, Topaz parity, and Apple Silicon performance are unverified.",
        "modifications": "No weight changes. Artifact filenames may be shortened; ONNX external data basename is preserved.",
    }


def write_manifests(root: Path) -> None:
    real = base_manifest("real-esrgan-general-x4v3-qualcomm-onnx-float-v0.68.0", "Real-ESRGAN General x4v3 (Qualcomm ONNX float export)", 4, 40, "real-esrgan-general-x4v3.onnx")
    real.update({
        "license": "BSD-3-Clause", "attribution": "Real-ESRGAN by Xintao Wang. ONNX export by Qualcomm Technologies, Inc. and/or its subsidiaries.",
        "artifacts": [{key: value for key, value in artifact.items() if key != "archive_member"} for artifact in REAL_ARTIFACTS],
        "license_files": [source["filename"] for source in TEXT_SOURCES[:2]],
        "sources": source_records([source["filename"] for source in TEXT_SOURCES[:3]]),
        "source": {"url": ARCHIVE_URL, "sha256": ARCHIVE_SHA256, "bytes": ARCHIVE_BYTES, "release": "v0.68.0", "model_card_revision": HF_REVISION, "original_weights_release": "v0.2.5.0", "original_model_commit": "a4abfb2979a7bbff3f69f58f58ae324608821e27"},
    })
    io_info = onnx_io(root / "models" / real["model_filename"])
    real.update({"input_name": io_info["inputs"][0]["name"], "output_name": io_info["outputs"][0]["name"], "onnx_io": io_info, "dynamic_input": False})
    atomic_write(root / "models" / "manifest.json", (json.dumps(real, indent=2) + "\n").encode())
    for scale in (2, 4):
        manifest = base_manifest(f"nomos-uni-span-multijpg-{scale}x-fp32-opset17", f"{scale}x NomosUni SPAN multijpg (Philip Hofmann)", scale, 32, "model.onnx")
        folder = root / "models" / f"nomos-{scale}x"
        io_info = onnx_io(folder / "model.onnx")
        license_files = [f"licenses/model-nomos-{scale}x-weight-grant.txt", "licenses/model-nomos-cc-by-4.0.txt", "licenses/model-nomos-span-architecture-apache-2.0.txt"]
        manifest.update({
            "license": "CC-BY-4.0", "architecture_license": "Apache-2.0",
            "attribution": f"{scale}xNomosUni_span_multijpg by Philip Hofmann (Helaman), licensed CC BY 4.0. SPAN architecture by Cheng Wan, Hongyuan Yu and collaborators, Apache-2.0.",
            "artifacts": [NOMOS_ARTIFACTS[scale]], "license_files": license_files,
            "sources": source_records(license_files),
            "source": {"url": f"https://github.com/Phhofm/models/releases/download/{scale}xNomosUni_span_multijpg/{scale}xNomosUni_span_multijpg_fp32_opset17.onnx", "release": f"{scale}xNomosUni_span_multijpg", "tag_commit": NOMOS_TAG_COMMIT, "sha256": NOMOS_ARTIFACTS[scale]["sha256"], "bytes": NOMOS_ARTIFACTS[scale]["bytes"]},
            "input_name": io_info["inputs"][0]["name"], "output_name": io_info["outputs"][0]["name"], "onnx_io": io_info,
            "dynamic_input": any(isinstance(dim, str) for dim in io_info["inputs"][0]["shape"]),
            "modifications": "No graph or weight changes. Original ONNX asset renamed model.onnx for packaging.",
        })
        atomic_write(folder / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
    checksum_paths = [root / source["filename"] for source in SOURCES]
    checksum_paths += [root / "models" / item["filename"] for item in REAL_ARTIFACTS]
    for scale in (2, 4):
        checksum_paths += [root / "models" / f"nomos-{scale}x" / "model.onnx",
                           root / "models" / f"nomos-{scale}x" / "manifest.json"]
    checksum_paths.append(root / "models" / "manifest.json")
    sums = "".join(f"{digest(path.read_bytes())}  {path.relative_to(root).as_posix()}\n"
                   for path in sorted(checksum_paths))
    atomic_write(root / "models" / "SHA256SUMS", sums.encode())


def verify(root: Path) -> None:
    for source in SOURCES:
        if not valid_file(root / source["filename"], source):
            raise ValueError(f"Missing or invalid source notice: {source['filename']}")
    pack_specs = [
        ("models/manifest.json", "real-esrgan-general-x4v3-qualcomm-onnx-float-v0.68.0",
         [{key: value for key, value in item.items() if key != "archive_member"} for item in REAL_ARTIFACTS]),
        ("models/nomos-2x/manifest.json", "nomos-uni-span-multijpg-2x-fp32-opset17", [NOMOS_ARTIFACTS[2]]),
        ("models/nomos-4x/manifest.json", "nomos-uni-span-multijpg-4x-fp32-opset17", [NOMOS_ARTIFACTS[4]]),
    ]
    for relative, expected_id, expected_artifacts in pack_specs:
        manifest_path = root / relative
        manifest = json.loads(manifest_path.read_text())
        if manifest.get("schema_version") != 1 or not manifest.get("artifacts"):
            raise ValueError(f"Invalid manifest: {relative}")
        if manifest.get("id") != expected_id or manifest["artifacts"] != expected_artifacts:
            raise ValueError(f"Manifest differs from pinned model specification: {relative}")
        for artifact in manifest["artifacts"]:
            if Path(artifact["filename"]).name != artifact["filename"]:
                raise ValueError("Model artifact must be a local basename")
            if not valid_file(manifest_path.parent / artifact["filename"], artifact):
                raise ValueError(f"Missing or invalid model artifact: {artifact['filename']}")
        for source in manifest["sources"]:
            if not valid_file(root / source["filename"], source):
                raise ValueError(f"Missing or invalid model source notice: {source['filename']}")
        print(f"VERIFIED {manifest['id']} ({len(manifest['artifacts'])} artifacts)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--download", action="store_true", help="Explicitly allow bounded, checksum-pinned build-time downloads")
    action.add_argument("--verify-only", action="store_true", help="Verify shipped files without any network access (default)")
    parser.add_argument("--destination", type=Path, default=ROOT, help="Repository-shaped pack destination")
    args = parser.parse_args()
    root = args.destination.resolve()
    try:
        if args.download:
            prepare_sources(root)
            prepare_models(root)
            write_manifests(root)
        verify(root)
    except (OSError, ValueError, KeyError, StopIteration, zipfile.BadZipFile) as error:
        parser.exit(1, f"Model pack verification failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

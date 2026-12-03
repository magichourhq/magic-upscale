#!/usr/bin/env python3
"""Remove proved unused PDF/virtual-keyboard Qt plugins from a task bundle.

Default is a dry run. --apply is required. Application imports and every ELF
DT_NEEDED edge are checked first. No XCB, Wayland, offscreen or multimedia
plugin is eligible for removal.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[1]
FIXED_PATHS = (
    "_internal/libQt6Pdf.so.6",
    "_internal/libQt6VirtualKeyboard.so.6",
    "_internal/PySide6/Qt/lib/libQt6Pdf.so.6",
    "_internal/PySide6/Qt/lib/libQt6VirtualKeyboard.so.6",
    "_internal/PySide6/Qt/plugins/imageformats/libqpdf.so",
    "_internal/PySide6/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so",
)
QML_ROOT = "_internal/PySide6/Qt/qml/QtQuick/VirtualKeyboard"
REMOVABLE_SONAMES = {"libQt6Pdf.so.6", "libQt6VirtualKeyboard.so.6"}


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def imports() -> list[dict]:
    result = []
    for path in sorted((ROOT / "magic_upscale").glob("*.py")):
        text = path.read_text()
        if re.search(r"QtPdf|QtVirtualKeyboard|QtQuick/VirtualKeyboard|qtvirtualkeyboard", text, re.I):
            raise ValueError(f"Application references a candidate module: {path}")
        nodes = []
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                statement = ast.get_source_segment(text, node) or ""
                if "PySide6" in statement:
                    nodes.append(statement)
        result.append({"filename": path.relative_to(ROOT).as_posix(), "sha256": digest(path), "qt_imports": nodes})
    return result


def is_elf(path: Path) -> bool:
    try:
        with path.open("rb") as source:
            return source.read(4) == b"\x7fELF"
    except OSError:
        return False


def inspect(bundle: Path) -> dict:
    if not shutil.which("readelf"):
        raise ValueError("readelf is required to prove the Linux ELF dependency closure")
    source_proof = imports()
    candidates = [bundle / name for name in FIXED_PATHS if (bundle / name).is_file() or (bundle / name).is_symlink()]
    qml = bundle / QML_ROOT
    if qml.exists():
        candidates.extend(path for path in qml.rglob("*") if path.is_file() or path.is_symlink())
    candidate_set = set(candidates)
    edges = []
    blockers = []
    for path in sorted(bundle.rglob("*")):
        if not path.is_file() or not is_elf(path):
            continue
        output = subprocess.run(["readelf", "-d", str(path)], capture_output=True, text=True, errors="replace", check=True).stdout
        needed = re.findall(r"Shared library: \[([^\]]+)\]", output)
        targeted = sorted(REMOVABLE_SONAMES & set(needed))
        if targeted:
            entry = {"filename": path.relative_to(bundle).as_posix(), "needed_candidates": targeted}
            edges.append(entry)
            if path not in candidate_set:
                blockers.append(entry)
    if blockers:
        raise ValueError("Candidate Qt library is required by a retained ELF: " + json.dumps(blockers))
    protected = [path for path in bundle.rglob("*") if path.is_file() and (
        "/plugins/platforms/" in path.as_posix()
        or path.name in {"libQt6Core.so.6", "libQt6Gui.so.6", "libQt6Widgets.so.6", "libQt6Multimedia.so.6", "libQt6MultimediaWidgets.so.6"}
    )]
    protected_proof = [{"filename": path.relative_to(bundle).as_posix(), "sha256": digest(path)} for path in sorted(protected)]
    removals = [{"filename": path.relative_to(bundle).as_posix(), "bytes": path.stat().st_size,
                 "sha256": digest(path), "symlink": path.is_symlink(),
                 "reason": "Unused PDF image decoding" if "pdf" in path.name.lower() else "Unused desktop virtual keyboard"}
                for path in sorted(candidates)]
    return {"schema_version": 1, "bundle": bundle.relative_to(ROOT).as_posix(), "application_import_proof": source_proof,
            "candidate_reverse_edges": edges, "removals": removals, "protected_files": protected_proof,
            "scope": "Desktop local-video workflow imports QtCore, QtGui, QtWidgets and QtMultimedia. PDF image decoding and an on-screen virtual keyboard are outside this workflow."}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist" / "MagicUpscale")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    if not bundle.is_dir() or not bundle.is_relative_to(ROOT / "dist"):
        parser.error("Only an existing generated distribution inside this repository's dist/ is eligible")
    proof = inspect(bundle)
    receipt = ROOT / "licenses" / "dependencies" / "bundle-pruning.json"
    if args.apply:
        for item in proof["removals"]:
            (bundle / item["filename"]).unlink()
        qml = bundle / QML_ROOT
        if qml.exists():
            for directory in sorted((p for p in qml.rglob("*") if p.is_dir()), reverse=True):
                directory.rmdir()
            qml.rmdir()
        for item in proof["protected_files"]:
            if digest(bundle / item["filename"]) != item["sha256"]:
                raise ValueError("Protected platform/multimedia file changed: " + item["filename"])
        # Recheck dependency closure after removal; a repeated run is an idempotent no-op.
        after = inspect(bundle)
        if after["removals"]:
            raise ValueError("Some eligible candidate files remain after pruning")
        proof["status"] = "applied_verified"
        if proof["removals"] or not receipt.exists():
            receipt.parent.mkdir(parents=True, exist_ok=True)
            receipt.write_text(json.dumps(proof, indent=2) + "\n")
    print(json.dumps({"status": proof.get("status", "dry_run"), "removed_or_planned": [item["filename"] for item in proof["removals"]], "protected_file_count": len(proof["protected_files"]), "receipt": str(receipt) if args.apply else None}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Validate and package the final local Linux build. No network or publication.

Run with the build interpreter, after committing all source, building, pruning,
and refreshing LICENSE-MANIFEST.json. Default is a read-only preflight; --create
explicitly overlays final notices and creates the local delivery artifacts.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import gzip
import hashlib
import json
import marshal
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def sha(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def record(path: Path, base: Path) -> dict:
    return {"filename": os.path.relpath(path, base), "bytes": path.stat().st_size, "sha256": sha(path)}


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def git(*arguments: str) -> str:
    return subprocess.run(["git", "--no-optional-locks", *arguments], cwd=ROOT, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


def clean_source() -> dict:
    status = git("status", "--porcelain=v1", "--untracked-files=all")
    if status:
        raise ValueError("Commit all tracked changes and untracked source before packaging:\n" + status[:4000])
    ignored = git("ls-files", "--others", "--ignored", "--exclude-standard", "-z").split("\0")
    for filename in filter(None, ignored):
        parts = Path(filename).parts
        allowed = (parts[0] in {".venv", "build", "dist", ".pytest_cache"}
                   or "__pycache__" in parts or any(part.endswith(".egg-info") for part in parts)
                   or filename.endswith(".spec") or parts[-1] == ".DS_Store")
        if not allowed:
            raise ValueError("Ignored material outside the reproducible build/cache allowlist: " + filename)
    files = []
    for filename in filter(None, git("ls-files", "-z").split("\0")):
        path = ROOT / filename
        if not path.is_file() or path.is_symlink():
            raise ValueError("Tracked source must be a regular retained file: " + filename)
        files.append(record(path, ROOT))
    digest = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "commit_timestamp": int(git("show", "-s", "--format=%ct", "HEAD")),
            "tracked_files": len(files), "tracked_file_inventory_sha256": digest,
            "local_refs": git("for-each-ref", "--format=%(objectname) %(refname)").splitlines()}


def regular_files(directory: Path) -> dict[str, Path]:
    result = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("Unexpected symlink in source/data directory: " + str(path))
        if path.is_file():
            result[path.relative_to(directory).as_posix()] = path
    return result


def same_files(expected: dict[str, Path], actual: dict[str, Path], description: str) -> None:
    if expected.keys() != actual.keys():
        raise ValueError(description + " file set differs: missing=" + str(sorted(expected.keys() - actual.keys()))
                         + ", extra=" + str(sorted(actual.keys() - expected.keys())))
    for name in expected:
        if expected[name].stat().st_size != actual[name].stat().st_size or sha(expected[name]) != sha(actual[name]):
            raise ValueError(description + " bytes differ: " + name)


def check_frozen_source(executable: Path) -> list[dict]:
    # Read code objects without executing the frozen application. Compile with
    # the exact build interpreter and compare code objects, including constants
    # and line tables. This catches stale application code after the last build.
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable))
    embedded = archive.open_embedded_archive("PYZ.pyz")
    modules = {}
    for path in sorted((ROOT / "magic_upscale").rglob("*.py")):
        relative = path.relative_to(ROOT).with_suffix("")
        parts = list(relative.parts)
        if parts[-1] == "__init__":
            parts.pop()
        modules[".".join(parts)] = path
    bundled_modules = {name for name in embedded.toc if name == "magic_upscale" or name.startswith("magic_upscale.")}
    if bundled_modules != modules.keys():
        raise ValueError("Frozen application module set differs from source checkout")
    checks = []
    for name, path in [*modules.items(), ("launcher", ROOT / "launcher.py")]:
        frozen = marshal.loads(archive.extract(name)) if name == "launcher" else embedded.extract(name)
        expected = compile(path.read_bytes(), frozen.co_filename, "exec", dont_inherit=True, optimize=0)
        if frozen != expected:
            raise ValueError("Frozen application code differs from committed source; rebuild: " + name)
        checks.append({"module": name, "source": record(path, ROOT), "code_objects_equal": True,
                       "frozen_code_sha256": hashlib.sha256(marshal.dumps(frozen)).hexdigest()})
    return checks


def preflight(bundle: Path, fixture_root: Path) -> tuple[dict, dict, dict, list[dict]]:
    source = clean_source()
    executable = bundle / "MagicUpscale"
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("Missing executable Linux bundle: " + str(executable))
    if os.uname().machine != "aarch64" or sys.platform != "linux":
        raise ValueError("This helper packages only the tested Linux ARM64 target")
    internal = bundle / "_internal"
    if internal.is_symlink() or not internal.is_dir():
        raise ValueError("Expected a real _internal directory inside the bundle")
    frozen_checks = check_frozen_source(executable)
    manifest = json.loads((ROOT / "LICENSE-MANIFEST.json").read_text())
    if (ROOT / manifest["bundle"]["path"]).resolve() != bundle:
        raise ValueError("License manifest identifies a different bundle path")
    native = {path.relative_to(bundle).as_posix(): path for path in bundle.rglob("*")
              if path.is_file() and (".so" in path.name or path.suffix in {".dylib", ".dll"})}
    retained = {value["filename"]: value for value in manifest["bundle"]["native_libraries"]}
    if native.keys() != retained.keys():
        raise ValueError("Native bundle file set changed; refresh license inventory --bundle first")
    for name, path in native.items():
        if path.stat().st_size != retained[name]["bytes"] or sha(path) != retained[name]["sha256"]:
            raise ValueError("Native bundle bytes changed; refresh license inventory: " + name)
    subprocess.run([sys.executable, "scripts/license_inventory.py", "--verify"], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "scripts/prepare_model_pack.py", "--verify-only"], cwd=ROOT, check=True)
    same_files(regular_files(ROOT / "models"), regular_files(bundle / "_internal" / "models"), "Bundled models")
    lock = json.loads((fixture_root / "fixture-lock.json").read_text())
    if len(lock["fixtures"]) != 3:
        raise ValueError("Expected the three frozen fixture entries")
    sources = {value["id"]: value for value in lock["sources"]}
    for fixture in lock["fixtures"]:
        relative = Path(fixture["path"])
        if relative.is_absolute() or ".." in relative.parts or relative.parts[0] != "frozen":
            raise ValueError("Unsafe fixture path")
        path = fixture_root / relative
        if path.stat().st_size != fixture["bytes"] or sha(path) != fixture["sha256"]:
            raise ValueError("Frozen fixture differs from its lock: " + str(relative))
        rights = sources[fixture["source_id"]]
        if not rights.get("license") or not rights.get("license_url") or not rights.get("rights_evidence"):
            raise ValueError("Missing original fixture rights evidence")
    if clean_source() != source:
        raise ValueError("Source changed during preflight")
    return source, manifest, lock, frozen_checks


def overlay_notices(bundle: Path, source: dict) -> dict:
    internal = bundle / "_internal"
    target = internal / "licenses"
    if target.is_symlink():
        raise ValueError("Refusing to overlay a symlinked license directory")
    expected = regular_files(ROOT / "licenses")
    previous = regular_files(target) if target.is_dir() else {}
    before = [record(path, bundle) for path in previous.values()]
    removed = []
    for name, path in previous.items():
        if name not in expected:
            path.unlink()
            removed.append(path.relative_to(bundle).as_posix())
    for name, path in expected.items():
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    copied = []
    for name in ["LICENSE", "LICENSE-MANIFEST.json"]:
        destination = internal / name
        if destination.is_symlink():
            raise ValueError("Refusing to overlay a symlinked notice file")
        shutil.copy2(ROOT / name, destination)
        copied.append(record(destination, bundle))
    same_files(expected, regular_files(target), "Final license overlay")
    for name in ["LICENSE", "LICENSE-MANIFEST.json"]:
        if sha(ROOT / name) != sha(internal / name):
            raise ValueError("Final notice overlay differs: " + name)
    return {"schema_version": 1, "source_commit": source["commit"],
            "checked_at_utc": datetime.now(timezone.utc).isoformat(),
            "precondition": "Committed clean source; frozen application code, native inventory, models and retained source hashes verified before overlay.",
            "previous_license_files": before, "removed_stale_notice_paths": removed,
            "overlaid_files": copied + [record(path, bundle) for path in regular_files(target).values()]}


@contextmanager
def reversible_overlay(bundle: Path, source: dict, stage: Path):
    """Restore only the notice overlay if archive creation/validation fails."""
    backup = stage / "notice-backup"
    backup.mkdir()
    internal = bundle / "_internal"
    names = ["licenses", "LICENSE", "LICENSE-MANIFEST.json"]
    present = []
    for name in names:
        path = internal / name
        if path.exists():
            present.append(name)
            if path.is_dir():
                shutil.copytree(path, backup / name)
            else:
                shutil.copy2(path, backup / name)
    try:
        yield overlay_notices(bundle, source)
    except BaseException:
        for name in names:
            path = internal / name
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
            if name in present:
                if (backup / name).is_dir():
                    shutil.copytree(backup / name, path)
                else:
                    shutil.copy2(backup / name, path)
        raise


def bundle_fingerprint(bundle: Path) -> dict:
    entries = []
    for path in sorted(bundle.rglob("*")):
        relative = path.relative_to(bundle).as_posix()
        if path.is_symlink():
            if not path.resolve().is_relative_to(bundle) or not path.resolve().exists():
                raise ValueError("Dangling or external bundle symlink: " + relative)
            target = os.readlink(path)
            entries.append({"filename": relative, "type": "symlink", "target": target,
                            "sha256": hashlib.sha256(os.fsencode(target)).hexdigest()})
        elif path.is_file():
            entries.append({**record(path, bundle), "type": "file", "executable": bool(path.stat().st_mode & 0o111)})
        elif path.is_dir():
            entries.append({"filename": relative, "type": "directory"})
        else:
            raise ValueError("Unsupported special bundle file: " + relative)
    digest = hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"schema_version": 1, "entry_count": len(entries), "inventory_sha256": digest, "entries": entries}


def make_tar(path: Path, bundle: Path, timestamp: int) -> None:
    with path.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            for entry in [bundle, *sorted(bundle.rglob("*"))]:
                name = "MagicUpscale" + ("/" + entry.relative_to(bundle).as_posix() if entry != bundle else "")
                info = archive.gettarinfo(str(entry), arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mtime = timestamp
                info.mode = 0o755 if info.isdir() or (info.isfile() and entry.stat().st_mode & 0o111) else 0o644
                if info.isfile():
                    with entry.open("rb") as data:
                        archive.addfile(info, data)
                else:
                    archive.addfile(info)


def make_zip(path: Path, files: dict[str, Path]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, source in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with source.open("rb") as data, archive.open(info, "w") as destination:
                shutil.copyfileobj(data, destination)


def reused_sources(manifest: dict, output: Path) -> list[dict]:
    values = list(manifest["source_catalog"]["sources"])
    for source in manifest["system_source_catalog"]["sources"]:
        values.extend([source.get("dsc", {}), *source.get("archives", [])])
    retained = {}
    for value in values:
        if value.get("status") != "retained_verified":
            continue
        path = (ROOT / value["filename"]).resolve(strict=True)
        if not path.is_relative_to(output / "sources"):
            raise ValueError("Retained source archive is outside the durable delivery/sources layout")
        current = record(path, output)
        if current["sha256"] != value["sha256"] or current["bytes"] != value["bytes"]:
            raise ValueError("Retained source archive changed: " + str(path))
        retained[current["filename"]] = current
    return [retained[name] for name in sorted(retained)]


def create(args, source: dict, manifest: dict, lock: dict, frozen_checks: list[dict]) -> None:
    output, bundle, fixtures = args.output_dir, args.bundle, args.fixtures
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    short = source["commit"][:12]
    names = {"app": f"MagicUpscale-{version}-linux-arm64-{short}.tar.gz", "models": f"offline-model-pack-{short}.zip",
             "source": f"magic-upscale-source-{short}.bundle", "fixtures": f"frozen-fixtures-{short}.zip",
             "fingerprint": f"BUNDLE-FINGERPRINT-{short}.json", "overlay": f"NOTICE-OVERLAY-RECEIPT-{short}.json",
             "manifest": f"DELIVERY-MANIFEST-{short}.json", "readme": f"README-{short}.md", "sums": f"SHA256SUMS-{short}"}
    if not args.replace:
        existing = [name for name in names.values() if (output / name).exists()]
        if existing:
            raise ValueError("Delivery artifact exists; use --replace explicitly to replace task-generated artifacts: " + str(existing))
    output.mkdir(parents=True, exist_ok=True)
    source_archives = reused_sources(manifest, output)
    estimated_bytes = sum(path.stat().st_size for path in bundle.rglob("*") if path.is_file() and not path.is_symlink())
    if shutil.disk_usage(output).free < 100 * 1024**3 + estimated_bytes * 2 + 1024**3:
        raise ValueError("Packaging would risk the required 100 GiB free-disk reserve")
    with tempfile.TemporaryDirectory(prefix=".package-", dir=output) as temporary, reversible_overlay(bundle, source, Path(temporary)) as overlay:
        stage = Path(temporary)
        fingerprint = bundle_fingerprint(bundle)
        write_json(stage / names["fingerprint"], fingerprint)
        overlay["final_bundle_fingerprint"] = record(stage / names["fingerprint"], stage)
        write_json(stage / names["overlay"], overlay)
        make_tar(stage / names["app"], bundle, source["commit_timestamp"])
        model_files = {"models/" + name: path for name, path in regular_files(ROOT / "models").items()}
        model_files.update({"licenses/" + path.name: path for path in (ROOT / "licenses").glob("model-*") if path.is_file()})
        model_files["docs/model-pack.md"] = ROOT / "docs/model-pack.md"
        make_zip(stage / names["models"], model_files)
        fixture_files = {value["path"]: fixtures / value["path"] for value in lock["fixtures"]}
        fixture_files["fixture-lock.json"] = fixtures / "fixture-lock.json"
        fixture_files["RIGHTS-AND-FIXTURES.md"] = ROOT / "docs/fixtures.md"
        make_zip(stage / names["fixtures"], fixture_files)
        subprocess.run(["git", "bundle", "create", str(stage / names["source"]), "--all", "HEAD"], cwd=ROOT, check=True)
        subprocess.run(["git", "bundle", "verify", str(stage / names["source"])], cwd=ROOT, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        gaps = "\n".join("- " + value for value in manifest["remaining_gaps"])
        readme = f"""# Magic Upscale local delivery

Development build {version}, source commit `{source['commit']}`. These are local artifacts; nothing is published. Linux ARM64 is the project's tested execution platform. Apple Silicon/macOS packaging and performance, and actual matched-setting Topaz comparisons, remain untested. This packaging operation verifies source/bundle consistency and bytes; consult the repository's docs/verification.md and retained test receipts for test results.

## Offline portable installation

On a Linux ARM64 desktop compatible with Ubuntu 24.04/glibc 2.39, keep a writable local folder for exports. A working X11 or Wayland session and normal host graphics/system facilities are required. This archive includes Python, the application runtime, model weights and discovered X11 libraries. It requires no application account, paid API or model download.

```sh
sha256sum -c {names['sums']}
tar -xzf {names['app']}
./MagicUpscale/MagicUpscale --doctor
./MagicUpscale/MagicUpscale
```

Import a clip, choose Preserve Detail or Clean Compression and 2x/4x output, preview, then select an output folder and start the queue. Original videos are never overwritten. The models are spatial, frame-independent substitutes; preview faces/text and inspect invented detail or flicker. No Topaz proprietary weights or exact-model-parity claim is included.

`{names['models']}` is the standalone offline model pack. Extract at a repository/application resource root so `models/` and `licenses/` remain siblings. Preserve the Real-ESRGAN external-data basename exactly. The runnable tar already includes the same models.

`{names['fixtures']}` contains only the three frozen small regression clips, their complete lock, and rights/attributions. The face is CGI and the product is procedural synthetic footage. Photographic/generated-AI face restoration and filmed product footage remain untested. Original public source clips are not duplicated in this fixture ZIP; their exact identities and transformation commands remain in the lock.

## Local source and original notices

`{names['source']}` includes all local Git refs plus HEAD. Restore from this delivery directory without accessing a remote:

```sh
git clone --no-checkout {names['source']} ../repo
git -C ../repo checkout {source['commit']}
```

The existing `sources/` directory contains retained native source archives and distro patches. Keep `repo/` and `delivery/` as siblings to preserve the source catalog's `../delivery/sources` paths. These archives are reused in place, not duplicated into the app/model/fixture archives. A source install still needs compatible dependency wheels or development tools; no offline wheelhouse is promised. Application code is GPL-3.0-or-later; model and dependency terms remain separate.

The final LICENSE-MANIFEST.json and complete licenses directory were explicitly overlaid into the runnable bundle after inventory verification. `{names['overlay']}` records the copies; `{names['fingerprint']}` records every final bundle file and symlink. `{names['manifest']}` records source identity, artifact bytes/SHA-256 and preserved provenance limits.

The current license/source provenance gaps remain explicit; this is not an unconditional redistribution-clearance or production-readiness claim:

{gaps or '- No remaining gap recorded by the supplied license manifest.'}

Retain the original notices, manifest and source materials. No hosted-source promise or new written source offer is created by this local package.
"""
        (stage / names["readme"]).write_text(readme)
        artifacts = [record(stage / name, stage) for key, name in names.items() if key not in {"manifest", "sums"}]
        receipt = {"schema_version": 1, "created_at_utc": datetime.now(timezone.utc).isoformat(), "source": source,
                   "application_version": version, "target": "linux-arm64", "publication": "none; local delivery only",
                   "status": {"linux_arm64": "tested platform; consult retained test receipts", "apple_silicon": "untested", "topaz": "untested"},
                   "license_manifest": record(ROOT / "LICENSE-MANIFEST.json", ROOT), "remaining_license_provenance_gaps": manifest["remaining_gaps"],
                   "frozen_application_source_checks": frozen_checks, "artifacts": artifacts,
                   "source_archives": {"directory": "sources", "duplicated": False,
                                       "files": source_archives, "total_bytes": sum(value["bytes"] for value in source_archives),
                                       "catalog": record(ROOT / "licenses/dependencies/source-pack.json", ROOT),
                                       "distro_catalog": record(ROOT / "licenses/dependencies/system-source-pack.json", ROOT)},
                   "validation_receipts": [record(path, output) for path in args.validation_receipt]}
        write_json(stage / names["manifest"], receipt)
        if clean_source() != source or bundle_fingerprint(bundle) != fingerprint:
            raise ValueError("Source or bundle changed during packaging; no final archives installed")
        listed = [*artifacts, record(stage / names["manifest"], stage), *source_archives]
        (stage / names["sums"]).write_text("".join(value["sha256"] + "  " + value["filename"] + "\n" for value in sorted(listed, key=lambda x: x["filename"])))
        for name in names.values():
            os.replace(stage / name, output / name)
        # Convenience entry points are mutable. Manifests and per-build sums
        # bind only versioned files so a later local candidate cannot invalidate
        # an earlier candidate's install instructions or checksum list.
        for key, alias in (("readme", "README.md"), ("sums", "SHA256SUMS")):
            staged_alias = stage / alias
            shutil.copyfile(output / names[key], staged_alias)
            os.replace(staged_alias, output / alias)
    print(json.dumps({"status": "packaged_locally", "source_commit": source["commit"], "delivery_manifest": str(output / names["manifest"]),
                      "artifact_count": len(names), "source_archives_reused": str(output / "sources")}, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist/MagicUpscale")
    parser.add_argument("--fixtures", type=Path, default=ROOT.parent / "fixtures")
    parser.add_argument("--output-dir", type=Path, default=ROOT.parent / "delivery")
    parser.add_argument("--create", action="store_true", help="Explicitly overlay final notices and create delivery archives")
    parser.add_argument("--replace", action="store_true", help="Replace existing task-generated delivery artifacts, never source archives")
    parser.add_argument("--validation-receipt", type=Path, action="append", default=[])
    args = parser.parse_args()
    args.bundle = args.bundle.resolve()
    args.fixtures = args.fixtures.resolve()
    args.output_dir = args.output_dir.resolve()
    args.validation_receipt = [path.resolve(strict=True) for path in args.validation_receipt]
    if not args.bundle.is_relative_to(ROOT / "dist") or args.bundle == ROOT / "dist":
        raise ValueError("Bundle must be a dedicated directory below this checkout's dist/")
    if args.output_dir.is_relative_to(ROOT) or args.output_dir == args.bundle:
        raise ValueError("Delivery output must be outside the source checkout and bundle")
    if args.output_dir != ROOT.parent / "delivery":
        raise ValueError("Preserve the existing sibling delivery/ directory and durable sources layout")
    source, manifest, lock, frozen_checks = preflight(args.bundle, args.fixtures)
    if args.create:
        create(args, source, manifest, lock, frozen_checks)
    else:
        print(json.dumps({"status": "preflight_passed_no_mutation", "source_commit": source["commit"],
                          "frozen_modules_verified": len(frozen_checks), "native_files_verified": len(manifest["bundle"]["native_libraries"]),
                          "remaining_license_provenance_gaps": manifest["remaining_gaps"]}, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, ImportError, KeyError, subprocess.CalledProcessError) as error:
        print("Packaging stopped: " + str(error), file=sys.stderr)
        raise SystemExit(1)

#!/usr/bin/env python3
"""Inventory this interpreter's installed wheels, notices and native libraries.

Run with the exact build interpreter. No network calls occur unless
--fetch-sources is supplied. An installed environment is not a final bundle.
"""

from __future__ import annotations

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
import urllib.parse
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
NOTICES = ROOT / "licenses" / "dependencies"
SOURCE_ROOT = ROOT.parent / "delivery" / "sources"
PYAV_COMMIT = "7687256d87f22f78cb75bb4aba94dc6e504c9983"
VENDOR_COMMIT = "fab22bcb12748a05f86683ac632fdb96994d970e"
VENDOR_ROOT = f"https://raw.githubusercontent.com/PyAV-Org/pyav-ffmpeg/{VENDOR_COMMIT}/"
NOTICE_RE = re.compile(r"^(?:licen[cs]e(?:[._-].*)?|copying(?:[._-].*)?|notice(?:[._-].*)?|copyright(?:[._-].*)?|thirdpartynotices.*)$", re.I)


def sha(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def record(path: Path, base: Path = ROOT) -> dict:
    try:
        relative = path.relative_to(base).as_posix()
    except ValueError:
        relative = os.path.relpath(path, base)
    return {"filename": relative, "bytes": path.stat().st_size, "sha256": sha(path)}


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def fetch_bytes(url: str, limit: int = 4 * 1024 * 1024) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "MagicUpscale-license-inventory/1"})
    with urllib.request.urlopen(request, timeout=45) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Source metadata exceeds bounded read: {url}")
    return data


def download(spec: dict) -> dict:
    destination = SOURCE_ROOT / spec["filename"]
    expected = spec.get("sha256")
    if destination.is_file() and (not expected or sha(destination) == expected):
        return {**spec, **record(destination), "status": "retained_verified"}
    url = spec["url"]
    # Same upstream bytes over TLS; original recipe URL is retained separately.
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    temporary = None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "MagicUpscale-license-inventory/1"})
        with urllib.request.urlopen(request, timeout=45) as response:
            with tempfile.NamedTemporaryFile(dir=SOURCE_ROOT, prefix=".source-", delete=False) as output:
                temporary = Path(output.name)
                total = 0
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    total += len(block)
                    if total > 256 * 1024 * 1024:
                        raise ValueError("Individual source archive exceeds bounded 256 MiB read")
                    output.write(block)
        actual = sha(temporary)
        if expected and actual != expected:
            raise ValueError(f"Source checksum mismatch: expected {expected}, got {actual}")
        os.replace(temporary, destination)
        return {**spec, **record(destination), "download_url": url, "status": "retained_verified"}
    except Exception as error:
        return {**spec, "status": "unavailable", "error": f"{type(error).__name__}: {error}"}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def extract_source_notices(source: dict) -> list[dict]:
    if source.get("status") != "retained_verified":
        return []
    archive_path = ROOT / source["filename"]
    target_root = NOTICES / "native-source-notices" / source["component"]
    result = []
    try:
        with tarfile.open(archive_path, "r:*") as archive:
            for member in archive:
                path = Path(member.name)
                if not member.isfile() or member.size > 2 * 1024 * 1024:
                    continue
                spdx_license = "LICENSES" in path.parts and path.suffix == ".txt"
                if (not NOTICE_RE.match(path.name) and not spdx_license) or ".." in path.parts:
                    continue
                # Notice files only. No source-provided path is extracted or executed.
                relative = Path(*path.parts[1:]) if len(path.parts) > 1 else path
                output_path = target_root / relative
                stream = archive.extractfile(member)
                if stream is None:
                    continue
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(stream.read())
                result.append({**record(output_path), "archive_member": member.name})
    except (tarfile.TarError, OSError) as error:
        source["notice_extraction_error"] = str(error)
    return result


def fetch_sources() -> dict:
    SOURCE_ROOT.mkdir(parents=True, exist_ok=True)
    upstream = NOTICES / "upstream-build-recipes"
    upstream.mkdir(parents=True, exist_ok=True)
    recipe_files = ["scripts/build-ffmpeg.py", "scripts/cibuildpkg.py", "README.rst",
                    "patches/ffmpeg.patch", "patches/gmp.patch", "patches/lame.patch",
                    "patches/twolame.patch", "patches/vorbis.patch", "patches/vpx.patch"]
    recipes = []
    for relative in recipe_files:
        data = fetch_bytes(VENDOR_ROOT + relative)
        path = upstream / ("pyav-ffmpeg-" + relative.replace("/", "-"))
        path.write_bytes(data)
        recipes.append({**record(path), "url": VENDOR_ROOT + relative})
    recipe = (upstream / "pyav-ffmpeg-scripts-build-ffmpeg.py").read_text()
    specs = []
    for node in ast.walk(ast.parse(recipe)):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "Package":
            continue
        values = {}
        for keyword in node.keywords:
            if keyword.arg in {"name", "source_url", "source_filename", "sha256"}:
                try:
                    values[keyword.arg] = ast.literal_eval(keyword.value)
                except (TypeError, ValueError):
                    pass
        if values.get("name") in {"fdk_aac", "nasm"}:
            continue  # Absent from this community ARM build.
        if "source_url" not in values:
            continue
        specs.append({"component": values["name"], "url": values["source_url"],
                      "filename": values.get("source_filename", values["source_url"].rsplit("/", 1)[1]),
                      "sha256": values["sha256"], "pin_origin": f"pyav-ffmpeg {VENDOR_COMMIT} build recipe"})
    specs += [
        {"component": "pyav", "filename": f"pyav-{PYAV_COMMIT}.tar.gz", "url": f"https://codeload.github.com/PyAV-Org/PyAV/tar.gz/{PYAV_COMMIT}", "pin_origin": "PyAV v16.0.1 exact commit"},
        {"component": "pyav-ffmpeg-recipes", "filename": f"pyav-ffmpeg-{VENDOR_COMMIT}.tar.gz", "url": f"https://codeload.github.com/PyAV-Org/pyav-ffmpeg/tar.gz/{VENDOR_COMMIT}", "pin_origin": "Vendor 8.0-2 exact commit, includes all patches and CI build recipe"},
        {"component": "numpy", "filename": "numpy-2.2.6.tar.gz", "url": "https://files.pythonhosted.org/packages/76/21/7d2a95e4bba9dc13d043ee156a356c0a8f0c6309dff6b21b4d71a073b8a8/numpy-2.2.6.tar.gz", "sha256": "e29554e2bef54a90aa5cc07da6ce955accb83f21ab5de01a62c8478897b264fd", "pin_origin": "Exact NumPy 2.2.6 PyPI sdist SHA-256; release source commit 2b686f659642080e2fc708719385de6e8be0955f"},
        {"component": "openblas-wheel-recipes", "filename": "openblas-libs-510428188c2a87260a0593796af9ce425f86ad8e.tar.gz", "url": "https://codeload.github.com/MacPython/openblas-libs/tar.gz/510428188c2a87260a0593796af9ce425f86ad8e", "pin_origin": "scipy-openblas64 v0.3.29.0.0 exact recipe commit; NumPy exact CI dependency"},
        {"component": "openblas", "filename": "openblas-8795fc7985635de1ecf674b87e2008a15097ffab.tar.gz", "url": "https://codeload.github.com/OpenMathLib/OpenBLAS/tar.gz/8795fc7985635de1ecf674b87e2008a15097ffab", "pin_origin": "OpenBLAS v0.3.29 exact commit selected by scipy-openblas64 recipe"},
        {"component": "qt-supermodule-recipes", "filename": "qt5-56657e036f579ae0b858ae8c9659a0f7b7a53407.tar.gz", "url": "https://codeload.github.com/qt/qt5/tar.gz/56657e036f579ae0b858ae8c9659a0f7b7a53407", "pin_origin": "Exact Qt supermodule dependency declared by PySide 6.10.1 coin/dependencies.yaml; includes ARM64 packaging configure recipe"},
    ]
    additional_recipes = {
        "numpy-2.2.6-pyproject.toml": "https://raw.githubusercontent.com/numpy/numpy/2b686f659642080e2fc708719385de6e8be0955f/pyproject.toml",
        "numpy-2.2.6-cibw_before_build.sh": "https://raw.githubusercontent.com/numpy/numpy/2b686f659642080e2fc708719385de6e8be0955f/tools/wheels/cibw_before_build.sh",
        "numpy-2.2.6-ci_requirements.txt": "https://raw.githubusercontent.com/numpy/numpy/2b686f659642080e2fc708719385de6e8be0955f/requirements/ci_requirements.txt",
        "qt-pinned-arm64-packaging-config.yaml": "https://raw.githubusercontent.com/qt/qt5/56657e036f579ae0b858ae8c9659a0f7b7a53407/coin/platform_configs/cmake_platforms.yaml",
    }
    for filename, url in additional_recipes.items():
        path = upstream / filename
        path.write_bytes(fetch_bytes(url))
        recipes.append({**record(path), "url": url})
    # Exact Qt source archive checksums come from the release's checksum file.
    qt_base = "https://download.qt.io/official_releases/qt/6.10/6.10.1/submodules/"
    qt_names = ["qtbase", "qtmultimedia", "qtdeclarative", "qtsvg", "qtshadertools", "qtimageformats", "qtwayland"]
    qt_checksum_error = None
    try:
        for name in qt_names:
            filename = f"{name}-everywhere-src-6.10.1.tar.xz"
            checksum_url = qt_base + filename + ".sha256"
            checksum_bytes = fetch_bytes(checksum_url)
            checksum = checksum_bytes.decode().split()[0]
            if not re.fullmatch(r"[a-f0-9]{64}", checksum):
                raise ValueError(f"No official checksum for {filename}")
            checksum_path = upstream / (filename + ".sha256")
            checksum_path.write_bytes(checksum_bytes)
            recipes.append({**record(checksum_path), "url": checksum_url})
            specs.append({"component": name, "filename": filename, "url": qt_base + filename,
                          "sha256": checksum, "pin_origin": checksum_url})
    except Exception as error:
        qt_checksum_error = f"{type(error).__name__}: {error}"
    # PySide's exact source commit supplies binding source, build scripts and notices.
    pyside_revision = subprocess.run(["git", "ls-remote", "https://github.com/qtproject/pyside-pyside-setup.git", "refs/tags/v6.10.1^{}", "refs/tags/v6.10.1"], capture_output=True, text=True, check=True).stdout.splitlines()
    if pyside_revision:
        chosen = next((line.split()[0] for line in pyside_revision if line.endswith("^{}")), pyside_revision[0].split()[0])
        specs.append({"component": "pyside-shiboken", "filename": f"pyside-setup-{chosen}.tar.gz", "url": f"https://codeload.github.com/qtproject/pyside-pyside-setup/tar.gz/{chosen}", "pin_origin": "PySide/Shiboken v6.10.1 exact source commit", "commit": chosen})
    # Qt's separate FFmpeg 7.1.2 must not be confused with PyAV's FFmpeg 8.0.
    specs.append({"component": "qt-ffmpeg", "filename": "ffmpeg-7.1.2.tar.xz", "url": "https://ffmpeg.org/releases/ffmpeg-7.1.2.tar.xz", "pin_origin": "Version string inside installed Qt FFmpeg binary; checksum recorded after retrieval"})
    flatbuffers_url = "https://raw.githubusercontent.com/google/flatbuffers/v25.12.19/LICENSE"
    flatbuffers_path = upstream / "flatbuffers-25.12.19-LICENSE.txt"
    flatbuffers_path.write_bytes(fetch_bytes(flatbuffers_url))
    recipes.append({**record(flatbuffers_path), "url": flatbuffers_url,
                    "role": "Missing wheel notice recovered from exact upstream version"})
    with ThreadPoolExecutor(max_workers=3) as pool:
        sources = list(pool.map(download, specs))
    for source in sources:
        source["notices"] = extract_source_notices(source)
    catalog = {"schema_version": 1, "source_root": os.path.relpath(SOURCE_ROOT, ROOT),
               "pyav_source_commit": PYAV_COMMIT, "pyav_vendor_commit": VENDOR_COMMIT,
               "qt_checksum_error": qt_checksum_error, "recipes": recipes, "sources": sources}
    write_json(NOTICES / "source-pack.json", catalog)
    return catalog


def fetch_wheel_provenance() -> None:
    from packaging.utils import parse_wheel_filename

    def fetch_one(distribution):
        name = distribution.metadata["Name"]
        version = distribution.version
        url = f"https://pypi.org/pypi/{name}/{version}/json"
        try:
            data = fetch_bytes(url)
            release = json.loads(data)
            wheel_text = (Path(distribution._path) / "WHEEL").read_text()
            tags = {line.removeprefix("Tag: ") for line in wheel_text.splitlines() if line.startswith("Tag: ")}
            wheels, sdists = [], []
            for item in release["urls"]:
                value = {"filename": item["filename"], "url": item["url"], "bytes": item["size"], "sha256": item["digests"]["sha256"]}
                if item["packagetype"] == "sdist":
                    sdists.append(value)
                elif item["filename"].endswith(".whl"):
                    candidate_tags = {str(tag) for tag in parse_wheel_filename(item["filename"])[3]}
                    if tags & candidate_tags:
                        wheels.append(value)
            return {"name": name, "version": version, "release_api": url,
                    "release_metadata_sha256": hashlib.sha256(data).hexdigest(),
                    "installed_wheel_tags": sorted(tags), "matching_wheel_artifacts": wheels,
                    "sdist_artifacts": sdists,
                    "evidence_limit": "Wheel candidates match installed name/version/tags. Installed metadata and native files are hashed separately; original wheel archives were not retained or compared byte-for-byte."}
        except Exception as error:
            return {"name": name, "version": version, "release_api": url, "error": str(error)}

    with ThreadPoolExecutor(max_workers=3) as pool:
        candidates = [distribution for distribution in metadata.distributions() if normalized(distribution.metadata["Name"]) != "magic-upscale"]
        result = list(pool.map(fetch_one, sorted(candidates, key=lambda d: d.metadata["Name"])))
    write_json(NOTICES / "wheel-provenance.json", result)


def fetch_system_sources() -> None:
    manifest = json.loads((ROOT / "LICENSE-MANIFEST.json").read_text())
    catalog_path = NOTICES / "system-source-pack.json"
    prior = json.loads(catalog_path.read_text()) if catalog_path.is_file() else {"sources": []}
    cached = {(value["source_package"], value["source_version"]): value for value in prior["sources"]}
    unique = {}
    for component in manifest.get("system_components", []):
        unique.setdefault((component["source_package"], component["source_version"]), component)

    def fetch_one(item):
        (source_name, source_version), component = item
        result = {"source_package": source_name, "source_version": source_version, "archives": []}
        try:
            previous = cached.get((source_name, source_version))
            if previous and previous.get("status") == "retained_verified":
                retained = [previous["dsc"], *previous["archives"]]
                if all((ROOT / value["filename"]).is_file() and (ROOT / value["filename"]).stat().st_size == value["bytes"] and sha(ROOT / value["filename"]) == value["sha256"] for value in retained):
                    return previous
            package = component["binary_package"].split(":", 1)[0]
            package_info = subprocess.run(["apt-cache", "show", package], capture_output=True, text=True, check=True).stdout
            binary_filename = re.search(r"^Filename: (.+)$", package_info, re.M)
            if binary_filename is None:
                raise ValueError("No package-pool filename in installed APT metadata")
            pool = binary_filename.group(1).rsplit("/", 1)[0]
            dsc_name = f"{source_name}_{source_version.split(':', 1)[-1]}.dsc"
            base = f"https://ports.ubuntu.com/ubuntu-ports/{pool}/"
            dsc_url = base + dsc_name
            archive_urls = {}
            try:
                dsc_data = fetch_bytes(dsc_url)
            except Exception:
                # Superseded source versions can disappear from the live pool.
                # Launchpad retains the exact publication and original files.
                query = urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": source_name,
                                                "version": source_version, "exact_match": "true"})
                publication = json.loads(fetch_bytes("https://api.launchpad.net/1.0/ubuntu/+archive/primary?" + query))
                if not publication.get("entries"):
                    raise ValueError("Exact source version absent from both live pool and Launchpad publications")
                publication_url = publication["entries"][0]["self_link"]
                urls = json.loads(fetch_bytes(publication_url + "?ws.op=sourceFileUrls"))
                archive_urls = {urllib.parse.unquote(url.rsplit("/", 1)[-1]): url for url in urls}
                dsc_url = archive_urls[dsc_name]
                dsc_data = fetch_bytes(dsc_url)
                result["publication_url"] = publication_url
            dsc_path = SOURCE_ROOT / dsc_name
            dsc_path.write_bytes(dsc_data)
            result["dsc"] = {**record(dsc_path), "url": dsc_url, "status": "retained_verified"}
            match = re.search(r"^Checksums-Sha256:\n((?: [^\n]+\n)+)", dsc_data.decode(), re.M)
            if match is None:
                raise ValueError("No SHA-256 source archive list in .dsc")
            for line in match.group(1).splitlines():
                expected, size, filename = line.split()
                if Path(filename).name != filename:
                    raise ValueError("Source archive filename is not a basename")
                value = download({"component": f"ubuntu-{source_name}", "filename": filename,
                                  "url": archive_urls.get(filename, base + filename), "sha256": expected,
                                  "dsc_expected_bytes": int(size), "pin_origin": dsc_url})
                if value.get("status") == "retained_verified" and value["bytes"] != int(size):
                    raise ValueError("Source archive size differs from .dsc")
                result["archives"].append(value)
            result["status"] = "retained_verified" if all(value.get("status") == "retained_verified" for value in result["archives"]) else "incomplete"
        except Exception as error:
            result.update(status="unavailable", error=f"{type(error).__name__}: {error}")
        return result

    SOURCE_ROOT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        values = list(pool.map(fetch_one, sorted(unique.items())))
    write_json(catalog_path, {"schema_version": 1, "sources": values,
              "verification": "Each archive was checked against the exact source-version .dsc SHA-256 and size. The .dsc was fetched over TLS; its OpenPGP signature was not independently authenticated."})


def wheel_inventory() -> list[dict]:
    from packaging.requirements import Requirement

    installed = {normalized(d.metadata["Name"]): d for d in metadata.distributions()}
    provenance_path = NOTICES / "wheel-provenance.json"
    provenance = {normalized(value["name"]): value for value in json.loads(provenance_path.read_text())} if provenance_path.is_file() else {}
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    pending = [normalized(Requirement(value).name) for value in project["project"]["dependencies"]]
    runtime = set()
    while pending:
        name = pending.pop()
        if name in runtime or name not in installed:
            continue
        runtime.add(name)
        for value in installed[name].requires or []:
            requirement = Requirement(value)
            if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
                pending.append(normalized(requirement.name))
    result = []
    for name, distribution in sorted(installed.items()):
        version = distribution.version
        entry = {"name": distribution.metadata["Name"], "version": version,
                 "role": "application" if name == normalized(project["project"]["name"]) else "runtime" if name in runtime else "build_or_test_environment",
                 "license_expression": distribution.metadata.get("License-Expression"),
                 "license_metadata_first_line": (distribution.metadata.get("License") or "").split("\n", 1)[0],
                 "project_urls": distribution.metadata.get_all("Project-URL") or [],
                 "wheel_artifact_provenance": provenance.get(name),
                 "requires_dist": distribution.requires or [], "notices": [], "metadata": [], "native_libraries": []}
        folder = NOTICES / "wheels" / f"{name}-{version}"
        seen_native = set()
        for item in distribution.files or []:
            relative = Path(str(item))
            source = Path(distribution.locate_file(item))
            if not source.is_file():
                continue
            notice = NOTICE_RE.match(relative.name) is not None and source.suffix not in {".py", ".pyc"}
            wheel_metadata = relative.name in {"METADATA", "WHEEL", "RECORD"} and ".dist-info" in str(relative)
            if (notice or wheel_metadata) and ".." not in relative.parts:
                output = folder / relative
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, output)
                entry["notices" if notice else "metadata"].append({**record(output), "installed_filename": str(item)})
            if (".so" in relative.name or source.suffix in {".dylib", ".dll"}) and source.resolve() not in seen_native:
                seen_native.add(source.resolve())
                entry["native_libraries"].append(native_record(source, Path(sys.prefix)))
        result.append(entry)
    return result


def native_record(path: Path, base: Path) -> dict:
    value = record(path, base)
    value["resolved_filename"] = os.path.relpath(path.resolve(), base)
    with path.open("rb") as source:
        is_elf = source.read(4) == b"\x7fELF"
    if shutil.which("readelf") and is_elf:
        dynamic = subprocess.run(["readelf", "-d", str(path)], capture_output=True, text=True, errors="replace").stdout
        value["needed"] = re.findall(r"Shared library: \[([^\]]+)\]", dynamic)
        if "libavcodec" in path.name:
            strings = subprocess.run(["strings", str(path)], capture_output=True, text=True, errors="replace").stdout.splitlines()
            value["ffmpeg_evidence"] = [line for line in strings if line.startswith("FFmpeg version ") or line.startswith("libavcodec license:") or "--enable-" in line]
        notes = subprocess.run(["readelf", "-n", str(path)], capture_output=True, text=True, errors="replace").stdout
        value["elf_build_ids"] = re.findall(r"Build ID: ([a-f0-9]+)", notes)
    return value


def system_inventory(bundle: Path | None, packages: list[dict]) -> list[dict]:
    """Map copied non-wheel ELF files back to exact installed distro packages."""
    if bundle is None or not shutil.which("dpkg-query"):
        return []
    known_names = {Path(value["filename"]).name for package in packages for value in package["native_libraries"]}
    ldconfig = shutil.which("ldconfig") or "/sbin/ldconfig"
    output = subprocess.run([ldconfig, "-p"], capture_output=True, text=True, errors="replace").stdout
    by_name = {match.group(1): Path(match.group(2)) for match in re.finditer(r"^\s*(\S+)\s+\([^\n]+\)\s+=>\s+(\S+)", output, re.M)}
    extension_root = Path(sysconfig.get_config_var("DESTSHARED"))
    by_name.update({path.name: path for path in extension_root.glob("*.so")})
    components = {}
    for path in bundle.rglob("*"):
        if not path.is_file() or path.name in known_names or not (".so" in path.name):
            continue
        source = by_name.get(path.name)
        if source is None or not source.exists():
            continue
        candidates = [source, source.resolve()]
        package_name = None
        for candidate in candidates:
            query = subprocess.run(["dpkg-query", "-S", str(candidate)], capture_output=True, text=True, errors="replace")
            if query.returncode == 0:
                owner_lines = [line for line in query.stdout.splitlines() if ": " in line and not line.startswith("diversion ")]
                if owner_lines:
                    package_name = owner_lines[0].split(": ", 1)[0]
                    break
        if package_name is None:
            continue
        if package_name not in components:
            query = subprocess.run(["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}", package_name], capture_output=True, text=True, check=True).stdout.split("\t")
            package_doc = package_name.split(":", 1)[0]
            copyright_path = Path("/usr/share/doc") / package_doc / "copyright"
            notice = None
            if copyright_path.is_file():
                target = NOTICES / "system-packages" / package_doc / "copyright"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(copyright_path, target)
                notice = {**record(target), "installed_source_path": str(copyright_path)}
            components[package_name] = {"binary_package": query[0], "binary_version": query[1],
                                        "source_package": query[2], "source_version": query[3],
                                        "copyright_notice": notice, "copied_libraries": [],
                                        "source_archive_status": "Exact distro source identity retained; source archive and distro patch/build recipe are not collected in this pack."}
        identical = sha(path) == sha(source)
        def build_ids(value):
            text = subprocess.run(["readelf", "-n", str(value)], capture_output=True, text=True, errors="replace").stdout
            return set(re.findall(r"Build ID: ([a-f0-9]+)", text))
        matching_ids = sorted(build_ids(path) & build_ids(source))
        components[package_name]["copied_libraries"].append({"bundle_filename": path.relative_to(bundle).as_posix(),
                                                           "installed_source": record(source, Path("/")),
                                                           "bundle_sha256": sha(path),
                                                           "bytes_identical_to_installed": identical,
                                                           "matching_elf_build_ids": matching_ids,
                                                           "provenance_status": "sha256_identical" if identical else "elf_build_id_match_after_packaging" if matching_ids else "name_only_candidate_unverified"})
    common = NOTICES / "system-common-licenses"
    common.mkdir(parents=True, exist_ok=True)
    for source in Path("/usr/share/common-licenses").iterdir():
        if source.is_file():
            shutil.copyfile(source, common / source.name)
    return list(sorted(components.values(), key=lambda value: value["binary_package"]))


def inventory(bundle: Path | None) -> dict:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    packages = wheel_inventory()
    source_file = NOTICES / "source-pack.json"
    sources = json.loads(source_file.read_text()) if source_file.is_file() else None
    models = []
    for manifest_path in sorted((ROOT / "models").rglob("manifest.json")):
        value = json.loads(manifest_path.read_text())
        models.append({"id": value["id"], "license": value["license"], "manifest": record(manifest_path), "sources": value.get("sources", [])})
    native = [value for package in packages for value in package["native_libraries"]]
    avcodec = [value for value in native if "libavcodec" in value["filename"]]
    bundled = []
    if bundle is not None:
        for path in sorted(bundle.rglob("*")):
            if path.is_file() and (".so" in path.name or path.suffix in {".dylib", ".dll"}):
                bundled.append(native_record(path, bundle))
    system_components = system_inventory(bundle, packages)
    system_catalog_path = NOTICES / "system-source-pack.json"
    system_catalog = json.loads(system_catalog_path.read_text()) if system_catalog_path.is_file() else None
    system_sources = {(value["source_package"], value["source_version"]): value for value in system_catalog["sources"]} if system_catalog else {}
    for component in system_components:
        source = system_sources.get((component["source_package"], component["source_version"]))
        if source is not None:
            component["corresponding_source"] = source
            if source.get("status") == "retained_verified":
                component["source_archive_status"] = "Exact source .dsc, original archives and distro patch/build archive retained and checked against .dsc SHA-256."
    gaps = [
        "NumPy's exact build recipe pins scipy-openblas64 0.3.29.0.0; its libgfortran GNU build ID matches the installed runtime. The dependency recipe uses a floating manylinux image, so exact compiler-source identity remains unestablished. Original GPLv3 plus GCC Runtime Library Exception terms are retained.",
        "Qt/PySide source and the declared ARM64 packaging configure recipe are pinned. Six of seven retained Qt module archive tags match its supermodule pins; qtdeclarative differs. No wheel-specific build receipt identifies which exact commit/configuration set produced the installed native wheel.",
        "ONNX Runtime's retained ThirdPartyNotices includes Eigen under MPL-2.0; exact Eigen source revision in the installed a83fc4d58c build still needs reconciliation with the matching ORT dependency manifest.",
    ]
    if bundle is None:
        gaps.append("No completed distribution was inspected; installed wheels include unused Qt Addons.")
    system_missing = sorted({value["source_package"] + "=" + value["source_version"] for value in system_components if value.get("corresponding_source", {}).get("status") != "retained_verified"})
    if system_missing:
        gaps.append("Copied distro libraries have exact source-package/version and copyright notices recorded, but corresponding source archives/distro patches remain unavailable for: " + ", ".join(system_missing))
    if sources:
        gaps.extend(f"Source unavailable for {value['component']}: {value.get('error', 'unknown')}" for value in sources["sources"] if value.get("status") != "retained_verified")
        if sources.get("qt_checksum_error"):
            gaps.append("Qt source checksum lookup failed: " + sources["qt_checksum_error"])
    else:
        gaps.append("No source catalog retained. Run --fetch-sources to collect exact pinned recipe/source material.")
    return {
        "schema_version": 1, "application": {"name": project["project"]["name"], "version": project["project"]["version"], "license": project["project"]["license"], "license_file": record(ROOT / "LICENSE")},
        "scope": "Installed build interpreter and optional final bundle; model terms are separate.",
        "platform": {"python": sys.version, "platform": sys.platform, "machine": os.uname().machine},
        "distribution_status": "Source and native-library inventory retained; unresolved source/build gaps remain. Do not advertise unconditional redistribution clearance.",
        "packages": packages, "models": models, "native_ffmpeg_evidence": avcodec,
        "system_components": system_components,
        "system_source_catalog": system_catalog,
        "system_common_licenses": [record(path) for path in sorted((NOTICES / "system-common-licenses").glob("*")) if path.is_file()],
        "inventory_receipts": [record(path) for path in [NOTICES / "source-pack.json", NOTICES / "system-source-pack.json", NOTICES / "wheel-provenance.json", NOTICES / "bundle-pruning.json", NOTICES / "post-prune-doctor.json", NOTICES / "post-prune-ui.json", NOTICES / "post-prune-ui.png", NOTICES / "onnxruntime-source-lookup.json", NOTICES / "onnxruntime-source-catalog.json", NOTICES / "build-provenance.json"] if path.is_file()],
        "source_catalog": sources, "bundle": {"path": os.path.relpath(bundle, ROOT) if bundle else None, "native_libraries": bundled},
        "license_findings": [
            "PyAV's Python/Cython layer is BSD-3-Clause. Its installed FFmpeg 8.0 native library directly links x264 and x265.",
            "Pinned pyav-ffmpeg 8.0-2 patch moves x264/x265 out of FFmpeg's GPL configure list; therefore embedded LGPL license text alone does not establish the combination's terms.",
            "The application's GPL-3.0-or-later distribution choice is compatible with a combined GPL-codec route, but does not replace notices, corresponding source or library-replacement obligations.",
            "Qt/PySide/Shiboken LGPL/GPL terms, PyInstaller's bootloader exception, permissive dependency notices, and independent weight licenses remain separate.",
            "The explicitly verified model-weight redistribution grants do not depend on resolving native wheel build reproducibility. Original native-library grants are retained, while missing exact corresponding-source/build provenance is disclosed separately.",
        ], "remaining_gaps": gaps,
        "verification_limits": ["Source archives and recipes have not been compiled to reproduce installed native binaries; no bit-reproducibility claim is made."],
    }


def verify(manifest_path: Path) -> None:
    manifest = json.loads(manifest_path.read_text())
    paths = []
    for package in manifest["packages"]:
        paths.extend(package["notices"] + package["metadata"])
    for component in manifest.get("system_components", []):
        if component.get("copyright_notice"):
            paths.append(component["copyright_notice"])
    paths.extend(manifest.get("system_common_licenses", []) + manifest.get("inventory_receipts", []))
    catalog = manifest.get("source_catalog")
    if catalog:
        paths.extend(catalog["recipes"])
        for source in catalog["sources"]:
            if source.get("status") == "retained_verified":
                paths.append(source)
            paths.extend(source.get("notices", []))
    if manifest.get("system_source_catalog"):
        for source in manifest["system_source_catalog"]["sources"]:
            if source.get("dsc"):
                paths.append(source["dsc"])
            paths.extend(value for value in source["archives"] if value.get("status") == "retained_verified")
    for value in paths:
        path = ROOT / value["filename"]
        if not path.is_file() or path.stat().st_size != value["bytes"] or sha(path) != value["sha256"]:
            raise ValueError(f"Inventory checksum mismatch: {value['filename']}")
    print(f"VERIFIED {len(paths)} retained notices, metadata, recipes and source archives; unresolved legal/build gaps remain explicit")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch-sources", action="store_true", help="Explicitly allow downloads of exact native source archives and recipes")
    parser.add_argument("--verify", action="store_true", help="Verify saved inventory files without networking or re-inventory")
    parser.add_argument("--fetch-system-sources", action="store_true", help="Fetch exact Ubuntu source/patch archives from the previously collected bundle inventory")
    parser.add_argument("--bundle", type=Path, help="Optional completed distribution directory to inventory")
    args = parser.parse_args()
    manifest_path = ROOT / "LICENSE-MANIFEST.json"
    if args.verify:
        verify(manifest_path)
        return 0
    NOTICES.mkdir(parents=True, exist_ok=True)
    if args.fetch_sources:
        fetch_sources()
        fetch_wheel_provenance()
    if args.fetch_system_sources:
        fetch_system_sources()
    value = inventory(args.bundle.resolve() if args.bundle else None)
    write_json(manifest_path, value)
    print(f"Inventoried {len(value['packages'])} distributions; {len(value['remaining_gaps'])} explicit source/build gaps")
    verify(manifest_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

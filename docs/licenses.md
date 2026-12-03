# Licenses and native distribution inventory

Magic Upscale application code is **GPL-3.0-or-later**. The bundled model weights keep their own BSD-3-Clause or CC BY 4.0 terms, described in [model-pack.md](model-pack.md). Third-party libraries keep their own notices and obligations. A single application license does not replace this inventory.

`LICENSE-MANIFEST.json` is the machine-readable record for the exact build environment and inspected `dist/MagicUpscale` directory. It contains package versions, original wheel metadata and notice hashes, native file hashes, ELF dependency edges/build IDs, model manifest hashes, retained source archives, original build recipes and concrete remaining source/build gaps. It distinguishes installed packages from files actually copied into the desktop bundle.

This public source snapshot includes the original model grants and dependency notices. Native binaries and the separately retained source-archive collection are not included. Two non-license diagnostic receipts, `post-prune-doctor.json` and `post-prune-ui.json`, are omitted because they contain private machine paths; their entries are removed from this public manifest. The original local inventory and receipts remain unchanged. The manifest's `publication_scope` records these omissions.

## Inspect or verify

Use the same interpreter that builds the application:

```bash
.venv/bin/python scripts/license_inventory.py --bundle dist/MagicUpscale
.venv/bin/python scripts/license_inventory.py --verify
```

These commands do not access the network. The first refreshes the local inventory and copies original installed notices. The second checks all retained notice, metadata, recipe and source archive hashes already named by the manifest. It does not assert that unresolved source provenance has been resolved.

The historical manifest refers to source archives outside this repository. Its complete `--verify` check requires that separate collection; a fresh GitHub clone does not contain it. Verify the included weights independently with `python scripts/prepare_model_pack.py --verify-only`.

For an explicitly authorized development source collection:

```bash
.venv/bin/python scripts/license_inventory.py --fetch-sources --bundle dist/MagicUpscale
# After collecting the current bundle inventory, add exact copied Ubuntu sources:
.venv/bin/python scripts/license_inventory.py --fetch-system-sources --bundle dist/MagicUpscale
```

Only the `--fetch-*` flags allow network access. Existing verified source archives are reused. Superseded Ubuntu versions absent from the live package pool are looked up by exact version in Launchpad's official source-publication API. Each original archive and distro patch archive is checked against the exact `.dsc` SHA-256 and byte count. The `.dsc` itself is fetched over TLS; this collector does not independently authenticate its OpenPGP signature.

The collection contains source code and build materials, not production logs or customer media. Archives are retained in `../delivery/sources`; their hashes and exact source URLs are recorded under `licenses/dependencies/`. Notice files are read from archives without executing their contents or extracting arbitrary archive paths.

The source collection is a local delivery artifact. It creates no hosted-source promise, written source offer, release or publication.

## Important runtime components

| Component in the inspected build | Terms and retained evidence |
| --- | --- |
| PyAV 16.0.1 Python/Cython layer | BSD-3-Clause. Exact installed `LICENSE.txt`, `METADATA`, `WHEEL` and `RECORD` are retained. The exact source commit is `7687256d87f22f78cb75bb4aba94dc6e504c9983`. |
| PyAV's FFmpeg 8.0 and codec libraries | The actual `libavcodec` directly links x264 and x265. This is a GPL-codec combination. Exact native files and dependency edges are recorded. The retained vendor recipe is `PyAV-Org/pyav-ffmpeg` release `8.0-2`, commit `fab22bcb12748a05f86683ac632fdb96994d970e`, including all patches, build scripts and SHA-256-pinned source ingredients. |
| Qt/PySide6/Shiboken 6.10.1 | Installed wheel metadata offers LGPL-3.0-only, GPL-2.0-only or GPL-3.0-only alternatives for the bindings. Native Qt modules and their third parties must be evaluated independently. Exact PySide/Shiboken source, module source archives and notices are retained. The observed build string identifies a shared ARM64 release build using GCC 13.3.0. |
| Qt's separate FFmpeg 7.1.2 | This is different from PyAV's FFmpeg 8.0. Its embedded configuration identifies the 7.1.2 source version, shared linkage, OpenSSL support, and LGPL-2.1-or-later text. The exact 7.1.2 source archive is retained separately. |
| ONNX Runtime 1.23.2 | MIT for ORT itself. Exact installed `LICENSE` and complete `ThirdPartyNotices.txt` are retained. Build information reports commit `a83fc4d58c`. Its third-party notices include Eigen under MPL-2.0, so an MIT-only summary would be incomplete. |
| NumPy 2.2.6 | BSD-3-Clause for NumPy, with separate bundled notices for OpenBLAS/LAPACK and compiler runtime libraries. The inspected OpenBLAS binary identifies version 0.3.29. The bundled libgfortran carries GPLv3 with the GCC Runtime Library Exception; that exception must not be discarded or described as ordinary GPL-only application code. |
| Pillow 12.0.0 | MIT-CMU plus the wheel's full bundled third-party notice. Native JPEG, TIFF, WebP, FreeType and other copied libraries are individually hashed. A library named in a composite notice is not automatically used by the application; the bundle inventory records actual files. |
| Pure Python dependencies | Original installed notices and metadata are retained for coloredlogs, humanfriendly, packaging, protobuf, sympy, mpmath and others. FlatBuffers 25.12.19 omitted a standalone license file from its installed wheel; its exact upstream-version Apache-2.0 license was recovered and retained. |
| Build/test tools | Recorded separately from runtime candidates. PyInstaller 6.17.0 includes its original GPL terms and bootloader exception. The exception and hook notices are retained. Installing a build/test tool does not mean the whole tool is shipped. |
| Copied Ubuntu libraries and Python interpreter | Each identified copied library is matched to the original installed bytes or ELF build ID, then to an exact binary/source package version. Original package copyright notices and referenced common license texts are retained. The source collector obtains the exact `.dsc`, upstream archives and distro patch/build archive when available, checking SHA-256 and byte count. Missing versions remain named explicitly. |

The model-weight grants are explicitly verified independently of native build provenance. Original native dependency grants are also retained. A missing binary reproduction or CI receipt is different from a missing license grant; it still limits claims about exact corresponding source and reproducibility. The full original Qt `LICENSES/*.txt` texts are retained with the other native notices.

`build-provenance.json` records the additional exact source chain. NumPy's release recipe pins `scipy-openblas64==0.3.29.0.0`; the matching official dependency wheel has the same GNU build ID for libgfortran as the installed NumPy runtime. The whole repaired files have different hashes. Its OpenBLAS source and wheel recipe are retained, but the floating manylinux image leaves the exact GCC source identity unresolved. Preserve the GCC Runtime Library Exception and its conditions alongside the GPL text.

PySide's exact source declares Qt supermodule commit `56657e036f579ae0b858ae8c9659a0f7b7a53407`. Its original ARM64 packaging configure arguments are retained. Six of seven retained module source archives have matching `.tag` commits; `qtdeclarative` is `08d8d40fbd98270e85ab18060d5da02766179b35` in the official 6.10.1 release archive versus `22fb5e739a2ea700448b22d34ade0d5c1927cb48` in the declared supermodule. That difference remains explicit. An upstream configuration file alone does not identify the actual wheel's CI execution.

## Why the application distribution uses GPLv3

PyAV's own BSD metadata does not describe all of its bundled native libraries. In the inspected wheel, `libavcodec` has direct ELF dependencies on `libx264-0e25dc1b.so.165` and `libx265-4d032ea2.so.215`.

The exact [vendor FFmpeg patch](https://github.com/PyAV-Org/pyav-ffmpeg/blob/fab22bcb12748a05f86683ac632fdb96994d970e/patches/ffmpeg.patch) moves x264 and x265 from the configure script's GPL list to its version-3 list. Consequently, the binary reports LGPL version 3 or later even though it links the GPL codecs. That embedded string alone is insufficient evidence for redistribution terms. The GPL-3.0-or-later application distribution is the coherent open-source route for this codec combination. It still needs the corresponding source and notices for the components actually shipped.

The local source pack includes the original FFmpeg 8.0 source archive, the exact vendor patch and build scripts, x264 source commit `32c3b801191522961102d4bea292cdb61068d0dd`, x265 4.1 source and the other named vendor dependencies. It does not rely on a generic current upstream homepage as a substitute for matching source.

To inspect the retained vendor build recipe without changing it, unpack the `pyav-ffmpeg-fab22bcb12748a05f86683ac632fdb96994d970e.tar.gz` archive and read `scripts/build-ffmpeg.py` and `scripts/cibuildpkg.py`. Its community build entry point is:

```bash
python scripts/build-ffmpeg.py --community /absolute/path/to/prefix
```

That is the captured upstream recipe, not a claim that it was recompiled here. It uses platform build tools and contains some floating tool/helper downloads; a reproducible rebuild must pin those inputs separately. No compiler or native-library rebuild was performed during this inventory.

## Pruned unused Qt components

The desktop workflow imports QtCore, QtGui, QtWidgets and QtMultimedia. It does not import QtPdf or QtVirtualKeyboard. Default packaging had nevertheless collected the PDF image decoder and virtual-keyboard input plugin.

`scripts/prune_bundle.py --apply --bundle dist/MagicUpscale` removes only the explicitly allowlisted PDF/virtual-keyboard files after checking application imports and every ELF `DT_NEEDED` edge. It refuses removal if a retained ELF still requires either library. XCB, Wayland, offscreen, Widgets and Multimedia libraries/plugins are protected and checked for unchanged hashes. A second run is an idempotent no-op.

The saved `bundle-pruning.json` records exact removed paths and hashes. The privately retained doctor and UI receipts record the frozen app loading its internal PyAV/ORT runtime, verifying all three model packs and displaying the before/after comparison after pruning. The included `post-prune-ui.png` is that historical offscreen screenshot, with Sintel attribution retained in the fixture notices. It demonstrates the tested offscreen GUI path; the separate real X11/XCB journey has its own evidence and host dependencies.

## Exact remaining limits

Use the current manifest's `remaining_gaps` as the authoritative list. At this stage, the outstanding classes are:

- The exact source revision of Eigen compiled into the ORT `a83fc4d58c` build. The original Microsoft notices, including its own upstream source information, are retained. Both the published GitHub source URL and an authenticated GitHub read returned 404 during this audit. Microsoft's official 3PC catalog returned only old ORT 0.4.0/Preview sources; the original response and exact lookup receipt are retained as `onnxruntime-source-catalog.json` and `onnxruntime-source-lookup.json`. Those older sources do not establish this wheel's revision. No paid source request was made.
- Exact compiler-source identity for NumPy's bundled libgfortran. The specific OpenBLAS dependency lineage is now established by the pinned recipe and matching GNU build ID, while its floating container input prevents an exact compiler-source claim.
- The exact Qt wheel build/commit set. Source versions, per-module archive tags and the original ARM64 packaging configure recipe are retained; one module tag differs from PySide's declared dependency pin, and no wheel-specific execution receipt resolves the choice. No matching native rebuild was performed.
- Any exact copied distro source version that the source collector cannot retrieve. The manifest records the binary package, source package/version, affected shipped filename, original copyright notice, and precise archive error.

These limits prevent an unconditional statement that every binary in the current package is fully cleared for arbitrary redistribution. They do not change the explicitly verified model grants. Bit-for-bit reproducibility and Mac packaging have not been demonstrated. Preserve the manifest, original notices and local source archives with the runnable delivery while these exact gaps are reconciled.

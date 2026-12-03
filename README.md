# Magic Upscale by Magic Hour

A free, open-source desktop app for local video restoration and 2×/4× upscaling. No account, API key, paid service or application telemetry. The supplied model pack is verified locally before inference. Files remain on your device.

**Development build.** Linux ARM64 is the available execution environment. Apple Silicon is the intended first desktop target, with a native Core ML option in the source. A macOS application build and Apple performance have not been verified. Actual Topaz outputs, quality, speed and memory comparisons are untested. Public Topaz documentation is the workflow reference, following the user's clarification that local Topaz access is not required for this repository.

![Magic Upscale running offline on Linux ARM64](docs/images/desktop-linux.png)

Actual Linux desktop capture using the original synthetic product fixture. This image demonstrates the interface, not a measured restoration-quality win.

## Use

1. Import videos, or drop a batch into the window.
2. Select a file, choose Preserve Detail or Clean Compression, an output scale and a model. Settings belong to each file.
3. Generate a two-second preview. Play the synchronized comparison, step through presentation frames, or click an image and inspect the matching pixel crop.
4. Choose an output folder and start the batch. Cancel and retry individual files. Each attempt receives a new name. The queue survives application restarts; interrupted work requires an explicit retry.
5. Review the export. A file is marked complete only after decoding, frame timestamps, final presentation endpoint, pixel aspect ratio and all copied audio tracks are checked. A JSON receipt records source/output/model hashes and settings beside it.

Saved comparisons are checked against their source and export receipts before playback. If a file has changed, select Retry to verify the current source and begin a new attempt. Earlier exports remain on disk.

Preserve Detail uses learned spatial restoration. Clean Compression adds mild spatial smoothing before restoration. Both use frame-independent models: neither is a temporal model, and reduced flicker is not guaranteed. Preview faces and small text because learned upscalers can invent detail.

## Run from source

Python 3.12 is the tested interpreter. Linux wheels require a recent ARM64 system compatible with Ubuntu 24.04/glibc 2.39. On Apple Silicon, use native arm64 Python and macOS 14 or later; that route is untested here.

For source execution on Ubuntu X11, install the standard Qt platform prerequisite `libxcb-cursor0` and use a working X11 desktop. The frozen Linux package includes its discovered X11 libraries. Wayland and XWayland are untested. Offscreen test success alone does not prove a desktop window can open.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/prepare_model_pack.py
.venv/bin/python -m magic_upscale --doctor
.venv/bin/python -m magic_upscale
```

The model preparer defaults to **offline verification**. The repository includes its weights. `--download` is a separate, explicit developer repair/acquisition command; the application never calls it. Source dependency installation needs an existing wheelhouse or network access. The packaged application includes its Python/runtime dependencies for offline installation and first launch.

For an offline source installation, obtain compatible wheels on a connected machine first, transfer them with the source and models, then use `pip install --no-index --find-links wheelhouse -r requirements.txt`. Do not use the Linux dependency lock on macOS.

```sh
# Fully local command-line export
.venv/bin/python -m magic_upscale --headless input.mp4 --output output-new.mp4 \
  --preset 'Preserve Detail' --model nomos --scale 2 --threads 2

# Build on the actual target OS/architecture. This is not cross-compilation.
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python scripts/build_app.py

# Meaningful media, model-integrity and desktop regressions
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
```

On a Mac with a compatible native runtime, select Core ML explicitly or pass `--provider coreml`. If it is unavailable, the app reports an error; it does not claim acceleration. CPU is the tested provider. Provider partitioning may still use the CPU, so a provider name is not a performance measurement.

## Current format boundaries

Supported path: one progressive, 8-bit SDR video stream, even raster dimensions, with audio tracks compatible with MP4/MOV stream copy. Pixel aspect ratio and the presentation timeline are retained. MP4 audio includes AAC, MP3, ALAC, AC3 and EAC3; MOV also permits the supported PCM formats listed in `media.py`.

Use self-contained video files for command-line exports. Desktop import rejects playlists, but the command-line path can accept a local playlist while hashing only the playlist itself. Referenced child files are not covered by that receipt. CLI playlist rejection remains an open limitation.

HDR/10-bit, interlacing, rotation/display transforms, missing frame timestamps/durations, unsupported audio, additional video/subtitle/data tracks, or an unrepresentable timeline produce an actionable error. The application does not silently drop tracks, tone-map HDR, force constant frame rate or overwrite a source. Phone rotation/HDR support remains a material limitation.

Output or native-model intermediate is bounded to 34 megapixels and an 8192-pixel longest side. Tiled inference limits temporary activation memory; export remains a serial worker. If a filesystem cannot provide an atomic no-overwrite hard link, choose a local APFS/ext4 output folder. Cancellation is checked between model tiles, frames and packets.

## Models, licenses and evidence

- [Upstream evaluation](docs/upstream-evaluation.md): REAL Video Enhancer and Video2X were evaluated before choosing a thin timestamp-preserving adapter. No AGPL upstream application code is copied.
- [Model pack](docs/model-pack.md): original, checksummed Nomos SPAN 2×/4× ONNX weights (CC BY 4.0) and Real-ESRGAN General x4v3 Qualcomm float ONNX export (BSD 3-Clause trained-model grant). SPAN architecture provenance is Apache 2.0.
- [License inventory](LICENSE-MANIFEST.json) and [license notes](docs/licenses.md): application GPL 3 or later; independent model, runtime, native codec and fixture terms. Retain all notices and source materials. Review any explicitly unresolved source/build gaps before redistribution.
- [Frozen fixtures](docs/fixtures.md): licensed compressed iPhone footage, a disclosed CGI face substitute and an original synthetic moving product-label test. Photographic/AI face footage and filmed product footage remain untested.
- [Verification guide](docs/verification.md) and [benchmark procedure](docs/benchmark-protocol.md): capabilities, required evidence and limits; final measured matches, differences and untested checks are in the accompanying evaluation pack. No proprietary Topaz weights are included and no exact-model-parity claim is made.
- [Recorded verification results](docs/verification-results.md): tested Linux workflows, regression counts and the limits of the retained measurements.

This repository distributes application source, checksummed model weights and their notices. The compiled desktop bundle and local evaluation archive are not included. Native dependency source/build provenance gaps are recorded in the license inventory; publishing this source does not clear those binaries for redistribution.

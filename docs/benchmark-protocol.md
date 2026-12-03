# Benchmark scope and reproducible review kit

The following procedure was written before the build clock. Its original wording is retained below. The frozen input identities are now in `docs/fixtures.md` and the accompanying `fixtures/fixture-lock.json`; the original preflight copy remains in the task evidence. The user subsequently clarified that local Topaz access is not required to build this repository. Therefore Topaz executable/model versions, native workflow capture and comparative output/performance results remain untested; public workflow documentation does not fill those fields.

The tested implementation exports H.264/yuv420p at 2× or 4× the exact frozen raster, preserving rational presentation timestamps, final video endpoint, pixel aspect ratio and supported audio packets/selection/labels. It uses libx264 `veryfast`, CRF 18, no B frames, `zerolatency`. These are reproducible application settings, not a claim that a Topaz encoder setting is identical. Both presets are tested with both named model families. Source and model hashes accompany every measured export.

The final evaluation pack records individual full-export wall time (including loading, hashing, inference, encoding and validation) and process high-water RSS. Shared-host contention is uncontrolled. No matched-device Topaz speed win, accelerator-memory measurement or time-to-usable-output win is established. The native UI recording proves workflow behavior, not controlled performance.

Anonymous A/B/C still panels compare the frozen source enlarged to the same crop size and the two named substitute model families at 2× Preserve Detail. A private mapping stays sealed until all available fixture ratings are locked. Disclose the single contributor/AI evaluator and still-only scope. Full side-by-side videos are separately supplied for temporal review; still ratings cannot establish less flicker. Synthetic product RGB reconstruction metrics use a known master and are not OCR accuracy, character fidelity or perceptual flicker scores.

For a future authorized Topaz/Mac run, fill the reference/device fields below before testing, use the identical fixture bytes, match the output rasters/timeline/codec settings as closely as the application permits, and preserve all mismatches. Do not call a nearby model or export weight parity.

---

# Frozen benchmark procedure

Status: criteria decided before implementation; actual fixture identities, Topaz version/settings and hardware remain unfilled. This document is not a completed benchmark or a rights clearance.

## Scope and primary wins

Restoration and spatial upscaling only. Exclude interpolation, stabilization, relighting, recoloring, grain synthesis and generative frame extension. Preserve the input presentation timeline and audio.

| Fixture | Primary win | Required guardrails |
| --- | --- | --- |
| Compressed phone clip | Less visible flicker and compression damage during motion at the matched output size. | No new halos, texture crawling, cadence changes, dropped/repeated presentation frames, visible audio drift or material loss of real edges. |
| Generated face shot | Better preservation of the source face, eye geometry, expression and temporal consistency. | No invented teeth, changed pupils, identity changes, unstable skin detail or disappearance of source features. A sharper-looking hallucination is a failure. |
| Product footage with small text | Better preservation and legibility of the actual printed characters and fine edges. | No substituted, merged, invented or missing glyphs. Exact text truth must be transcribed before output scoring. |

Time to usable output is a secondary win on all three: measure from the same user-visible starting event through a verified playable export, including import, preview generation, queue/setup and export. Report processing-only runtime separately. Never call a speed win when the file fails fidelity, playback, timing or audio checks.

## Input lock

For each actual clip save a fixture ID, source/owner, explicit permission/license, allowed local use and output-sharing scope, source URL or authorized local path, SHA-256, byte count, ffprobe version, codec/pixel format, dimensions, rotation, color metadata, exact time base, presentation timestamps/duration and audio layout. Freeze a bounded segment containing motion, scene detail and the relevant failure case. Keep the source unchanged. Record any crop/compression transform and its exact command/hash as a separate derived fixture.

Choose clip duration/resolution only after test hardware is accessible, then freeze them before the clock. Do not replace a difficult clip after seeing outputs. Rights-cleared does not automatically mean publicly redistributable. Package fixtures/comparison outputs only to the extent the recorded grants permit.

## Reference lock and capture

Use the authorized installed Topaz copy. Record application version/build, OS/device, model name/version/file hashes where lawfully readable, all restoration controls, scaling, enhancement order, frame-rate behavior, encoder/version, codec/profile, pixel format, quality target, color/rotation handling and audio settings. Disable optional operations outside scope and auto-updates during the benchmark if the authorized app exposes that control. Retain lawful screenshots/recording of import → preview → queue → export and export readback. Do not extract, redistribute or circumvent access to proprietary model weights.

Match actual output dimensions, frame timeline, codec/profile/pixel format and comparable quality settings where both apps expose them. Record every setting that cannot be matched, including encoder differences. Hash the reference inputs, settings record and exports. Pin the Topaz executable/model identities actually used rather than claiming the publicly latest version was tested.

## Blind quality comparison

Create anonymous A/B assignments per fixture and retain the randomization mapping separately until scores are locked. Compare synchronized full-frame playback, identical pixel-coordinate crops at 100% scale and frame-step pairs around motion and cuts. Preserve the uncropped full videos as evidence. Score text and face fidelity, flicker, invented detail and overall usable-output preference independently; permit ties and failure results. Record rater identity/role, order and scores. If only one evaluator is available, disclose that limitation; do not claim independent user validation or statistical significance from three clips.

Automated text/face/temporal measurements may support the review but do not replace source-aware inspection. Distinguish reference truth, generated-source fidelity, subjective preference and model scores. A simple frame difference can reflect motion and must not be labeled flicker without motion control.

## Performance and correctness

Run comparisons on the same device and power mode with competing task load recorded. Record cold first-use/model-load time separately from warmed inference. Use the same frozen presets across all clips. Retain elapsed wall-clock time, processing-only time, peak process-tree memory and platform measurement method. On Apple Silicon distinguish process resident memory, accelerator/shared memory and any system-wide memory-pressure measurement. Do not compare Linux CPU runtime with Topaz on a different GPU as an algorithm speed result.

Verify output decoding, exact raster dimensions, frame count and presentation timestamp sequence against intended scaling/timeline; compare audio stream layout, start/end times and sample counts. Where the chosen container/codecs permit, copy audio without reencoding; record a separately verified conversion when required. Check rotated phone video and variable frame rate explicitly. Never silently force constant frame rate or discard additional audio tracks.

Choose the worst material failure after initial evaluation, record its evidence and change, then rerun that exact fixture and the relevant regressions with a fresh head/settings receipt. Keep original and repaired outputs distinct. If no safe repair fits the scope/time, retain the failure in the delivery matrix.

## Offline clean installation

Use a clean user/environment with no prior app, model cache, package download cache or development virtual environment. Transfer only the final app/runtime, checksummed model pack, licenses and install instructions. Disable networking at the OS/sandbox boundary before installation and launch. Prove import → preview → upscale → export, queue cancel/retry, and output playback with the fixed fixtures; record denied/outbound attempts as well as successful work. An environment variable or a promise in the README is insufficient network isolation.

Final status must distinguish offline inference on a developer machine, offline first launch, offline installation and a packaged Apple Silicon build actually tested. Untested items stay untested.

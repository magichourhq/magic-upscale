# Recorded verification results

These are retained local results for runtime source commit `efc1785bd39f96a96d14fbd7d40329d236b29f9c`, preserved in the local build history. The public repository starts from a fresh snapshot, updates documentation and omits two private-path diagnostic receipts as described in the [license notes](licenses.md). The application modules, launcher and model bytes are unchanged. Full raw receipts, comparison videos and the compiled application remain separate local deliverables and are not included in this source repository.

## Tested environment and behavior

Linux ARM64 CPU, Ubuntu 24.04, glibc 2.39 and a native X11/XCB desktop were tested. The source suite recorded **229 passed tests and two expected skips**, with no failures or errors.

The exact packaged Linux application passed a fresh isolated installation with networking disabled and developer runtimes hidden. Six neural exports exercised all three bundled model graphs. The application traces recorded zero IP calls during that test. External desktop input separately exercised file and folder dialogs, preview, synchronized comparison, pixel inspection, active cancel, Retry and full export. A confirmed close during processing, reopening the saved Cancelled queue and retrying to completion also passed. These are bounded cases, not proof for every input or platform.

All **24 fixed fixture exports** passed independent media checks. The historical matrix retains seven runs using an older media module, fourteen using the final media module and three whose original module attribution is unknown. Later pointwise output reproductions do not change those original attributions. Do not describe all 24 as exports from the final packaged build.

A separate exact-package test completed 576 frames from a 24-second repeated CGI clip, with all 13 strict independent media/audio checks passing. The command took about 908.6 seconds on a shared host. The maximum observed app RSS across 903 process samples was 227,991,552 bytes. These sampled measurements exclude other processes and accelerator memory and do not prove a general memory bound or absence of leaks.

A six-second phone test completed 177 frames and preserved the presentation timestamps and decoded audio. Its independent strict audit still found a **one-microsecond track-header/system-FFprobe difference**. Those strict equality checks remain failed; the native presentation result is separately qualified.

The local results-page ZIP passed all 24 browser metadata cases and six muted playback, seeking and resume cases. Five native screenshots were directly inspected. This supports local rendering and codec behavior, not audibility or exact browser A/V synchronization.

## Remaining gaps

- Native Apple Silicon/macOS installation, Core ML execution and performance remain untested. A strongest-model hardware exception was not established.
- No installed Topaz version was pinned or executed. There are no matched Topaz outputs or quality, speed or memory comparisons, and no exact-model-parity claim.
- The face fixture is Sintel CGI, not photographic or generated-AI footage. The product fixture is original procedural footage, not a filmed product. The phone clip was publicly licensed and previously transcoded.
- AI still and sparse-sequence reviews did not establish a usable exact-text winner, human acceptance, reduced perceptual flicker or time to accepted output. Models can smooth texture and invent detail. Reconstruction metrics do not establish legible letters or identity preservation.
- The command-line path can accept a local playlist without hashing its referenced children. Use self-contained input files. Desktop import rejects playlists.
- Three native dependency provenance classes remain unresolved: exact ORT Eigen revision, NumPy compiler-source identity and the Qt wheel build/module set. Source publication does not clear the separate compiled bundle for redistribution.

Code, weights, dependencies and fixtures keep separate terms. See the [model grants](model-pack.md), [license inventory](../LICENSE-MANIFEST.json), [native license notes](licenses.md) and [fixture descriptions](fixtures.md).

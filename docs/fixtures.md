# Frozen regression fixtures

The fixture pack is kept beside the checkout in `../fixtures`, with public/original sources in `source`, derived test clips in `frozen`, and exact hashes, transformation commands, rights and audio/frame-timestamp metadata in `fixture-lock.json`. Contact sheets and first-frame inspection images are in `../evidence/fixtures`.

This small set tests the implemented workflow and regressions. It contains no Topaz output and supports no measured Topaz quality/performance or exact-model-parity claim.

| Frozen clip | Provenance and transformation | Predeclared primary win |
| --- | --- | --- |
| `compressed-phone.mp4` | Four seconds from source seconds 4–8 of an authentic iPhone 6 sea/rock recording. Scaled/cropped to 216×384 and deliberately compressed. | Less visible flicker and compression damage during moving waves, with preserved rock edges and no invented texture, audio drift or cadence changes. |
| `cgi-face.mp4` | Three seconds from source seconds 15–18 of the Blender film Sintel, scaled to 256×144. Both overview and detailed half-second source contact sheets were inspected before selecting this continuous close-up, excluding the preceding cut. | Preserve eyes, mouth, expression and temporal consistency. Invented features or changed geometry fail. |
| `synthetic-product-text.mp4` | Four-second original procedural moving packshot. A lossless 768×432 master is scaled to 384×216 and compressed. | Preserve exact printed characters and fine edges during motion. Invented, substituted, merged or missing glyphs fail. |

The face is CGI animation, not a photographic or generative-AI face fixture. The product is synthetic, not filmed packaging. These are disclosed substitutes; those original use cases remain untested. The public phone source has already been transcoded by Commons and does not prove original-camera VFR, rotation, HDR or multiple-audio behavior.

The product label truth is `MAGIC UPSCALE`, `LOCAL RESTORE`, `SERIES 2048`, `NET 250 mL`, `LOT MH-1202`, and `ABC 0O1Il8B`. Its tone is an original 440 Hz sine wave. Small characters are intentionally difficult after compression. Sharper invented letters are a failure.

Audio in these derived MP4 fixtures is deliberately converted from the source Vorbis/PCM to AAC for compatibility. That is fixture preparation, not evidence that the application preserves audio. The application must preserve the frozen input's own audio and presentation timeline. Frame PTS, stream time bases, sample counts and source-versus-derived identities are retained in the lock.

Reproduce using the existing Python/Pillow and FFmpeg installations, without installing dependencies:

```sh
python3 scripts/prepare_fixtures.py --inspect-only
# Inspect the generated contact sheets before relying on the selected segment.
python3 scripts/prepare_fixtures.py --offline
```

Omit `--offline` only to acquire the two pinned public sources when missing. Every public source is checked against its fixed byte count and SHA-256 before use. All video operations use at most two FFmpeg/filter threads, and generated frames are piped rather than retained as an image sequence. Originals are never modified. Reproduction refreshes generated derivatives and the lock timestamp, so retain the original frozen lock alongside any separately named new benchmark set.

For review, compare anonymous A/B outputs at synchronized full-frame playback and the same 100% pixel crop. Record text/face preservation, flicker and invented detail separately, allowing ties/failures. Record elapsed processing time and peak memory. A speed improvement counts only for a correctly decoded, usable output with valid audio/timing and no material fidelity regression. Do not infer statistical superiority from three clips or a single evaluator.

## Rights and attribution

Phone: [Rialto Beach by senapa (Steven Pavlov)](https://commons.wikimedia.org/wiki/File:2018-04-21,_Rialto_Beach,_Olympic_National_Park.webm), [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). Commons records iPhone 6 capture and a license review dated February 13, 2020. Changes: trimmed, cropped/scaled and recompressed. The separate source is 2,351,357 bytes, SHA-256 `61d4cbbb44129e07af28508c84cf386527a1f650c71203eac329640b78954ddc`.

Face: [Sintel extract](https://commons.wikimedia.org/wiki/File:Sintel_extract_new.ogv), copyright Blender Foundation, [www.sintel.org](https://www.sintel.org), [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). Changes: trimmed, scaled and recompressed. [Official redistribution grant](https://durian.blender.org/sharing/). Commons records human license review on October 30, 2011. The separate source is 6,607,237 bytes, SHA-256 `c592697ea7837136904e1e09e4b5aada1e449c95c3b4a660a29c7838c5be3abc`.

Product: original graphics, generic label, motion and sine tone created locally for this app. Dedicated to [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). The graphic renders the system DejaVu Sans font; no font binary is copied or bundled. [DejaVu license](https://dejavu-fonts.github.io/License.html). No customer media, paid API or third-party photograph/logo is used.

Retain these notices and source/license links with redistributed fixtures and comparison derivatives. App code, model weights, dependencies and fixture media have separate terms.

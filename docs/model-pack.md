# Offline model pack

The repository includes three real neural super-resolution models. The app does not download weights, require an account, or call a paid service. The pack uses unmodified public ONNX exports, with notices and exact artifact checksums. None is a Topaz model. No claim of exact Topaz parity or strongest available restoration quality is made.

The initial compact baseline is **Real-ESRGAN General x4v3, Qualcomm ONNX float export v0.68.0**. The two **NomosUni SPAN multijpg** models are smaller alternatives for measuring local speed and preservation. They process individual frames. They do not perform temporal restoration, and can amplify flicker or invent texture. Text, identity, motion and compression behavior must be compared on the fixed fixtures.

## Verify without networking

Run from the repository root:

```bash
python3 scripts/prepare_model_pack.py --verify-only
```

This command uses only Python's standard library and local files. It verifies the pinned artifact IDs, bytes, hashes and saved source notices. It does not initialize inference or open a network connection. A missing or changed file fails verification.

You can also check the complete shipped list, including manifests and notices:

```bash
sha256sum -c models/SHA256SUMS
# macOS equivalent:
shasum -a 256 -c models/SHA256SUMS
```

The checksum list uses paths relative to the repository root. Checksums detect corruption and accidental changes; they are not a signed release or a notarization claim.

## Re-create the pack during development

```bash
python3 scripts/prepare_model_pack.py --download
```

Only this explicit flag allows network access. Downloads are bounded and pinned by both byte count and SHA-256. The Real-ESRGAN ZIP is read in memory and only two allowlisted members are written. No temporary archive or untrusted archive pathname is extracted. Already verified model files and notices are reused. This preparation command is separate from the desktop app and is never called by inference.

## Files and runtime contract

| Manifest | Model | Input | Scale | Default tile and halo |
| --- | --- | --- | --- | --- |
| `models/manifest.json` | Real-ESRGAN General x4v3 | Float32 RGB NCHW, exactly 1×3×128×128 | 4× | 128 input, 40 pixels of context on each side |
| `models/nomos-2x/manifest.json` | 2xNomosUni_span_multijpg | Float32 RGB NCHW, dynamic height and width | 2× | 192 input, 32 pixels of context on each side, 128-pixel core |
| `models/nomos-4x/manifest.json` | 4xNomosUni_span_multijpg | Float32 RGB NCHW, dynamic height and width | 4× | 192 input, 32 pixels of context on each side, 128-pixel core |

All inputs use RGB values in `[0, 1]`. The Real-ESRGAN input name is `image` and output name is `upscaled_image`. The Nomos input and output names are `input` and `output`. The model graph metadata was read directly without importing an inference package. Nomos output shape symbols repeat the input symbol names; runtime must check the actual output dimensions against the author's declared scale.

The Real-ESRGAN graph is stored as `models/real-esrgan-general-x4v3.onnx`. Its external weights must remain beside it as **`models/real_esrgan_general_x4v3.data`**. That basename is referenced inside the unchanged ONNX graph. Renaming the `.data` file breaks loading. Nomos graphs are self-contained and each is named `model.onnx` in its own directory.

Tile borders need reflected context and a cropped halo. Joining isolated tiles without context causes seams. These halo values are explicit conservative application settings, not upstream benchmark settings or a proof of seamless output. Compare seams, full-frame reference crops and boundary behavior before changing them.

## Exact model bytes

| Artifact | Bytes | SHA-256 |
| --- | ---: | --- |
| Real-ESRGAN `.onnx` | 165,681 | `604aa55f73e84ffc2e423289c5e3973478476a67c8bf0b6ac85d8ed1958dd35e` |
| Real-ESRGAN external `.data` | 4,836,096 | `512d0ec9940c2e9d85d27f2952f12a0b77b7841dc22df4ce9f3ea458bc98f37f` |
| Nomos 2× FP32 ONNX, opset 17 | 1,655,053 | `4c088922fcb40584a95a1b98009e3042a61ada46f237a9e72e8a2ed127832004` |
| Nomos 4× FP32 ONNX, opset 17 | 1,717,409 | `a435b009109e72c50ce95927dab0a6dde63e594cf57ba5a18ba63da67355698a` |

The original [Qualcomm v0.68.0 FLOAT ONNX archive](https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/real_esrgan_general_x4v3/releases/v0.68.0/real_esrgan_general_x4v3-onnx-float.zip) is 4,541,756 bytes, SHA-256 `b9201fd659b77335fcd746bde63d30a989c86a6f479744127a7678df806682c5`. Each manifest records the original artifact URL and source notice hashes.

## Redistribution and attribution

These grants apply to different materials. The desktop application's license does not replace them.

| Material | License and retained evidence |
| --- | --- |
| Real-ESRGAN trained weights and exported graph | BSD-3-Clause. Qualcomm's [trained-model LICENSE at pinned model-card revision](https://huggingface.co/qualcomm/Real-ESRGAN-General-x4v3/blob/2ef2b745d63709b23b2aedb313d1052107b11c70/LICENSE) explicitly points to the original trained model's license. Full Xintao Wang BSD notice and the exact Qualcomm grant/card are saved under `licenses/model-real-esrgan-*`. |
| Nomos 2× and 4× trained weights and ONNX graphs | CC BY 4.0, explicitly declared by Philip Hofmann in the [2× release](https://github.com/Phhofm/models/releases/tag/2xNomosUni_span_multijpg) and [4× release](https://github.com/Phhofm/models/releases/tag/4xNomosUni_span_multijpg). The release body grants, source URLs, capture date and complete CC BY 4.0 text are saved under `licenses/model-nomos-*`. Attribute the author and license, retain the source link, and describe modifications. We changed packaging filenames only. |
| Original SPAN architecture source | Apache-2.0, separately recorded from the original [SPAN `LICENSE.txt` at pinned commit](https://github.com/hongyuanyu/SPAN/blob/c77a5917759f09e66fbc7124220c5afc5ee221e5/LICENSE.txt). No SPAN Python implementation or training repository is bundled. The author's weight license remains CC BY 4.0. |

Model licensing is explicit; this is not a claim that every training image's provenance has been independently audited. Keep code, inference dependencies, models and fixture rights separate in a distribution manifest.

The appropriate product attribution is:

> Real-ESRGAN by Xintao Wang, BSD 3-Clause. ONNX export by Qualcomm Technologies, Inc. and/or its subsidiaries. NomosUni SPAN multijpg by Philip Hofmann (Helaman), CC BY 4.0. No trained weights were modified.

## Apple Silicon and tested hardware

The compact models target ONNX Runtime's CPU provider on Linux ARM and macOS ARM; only Linux execution was tested. The [official CoreML provider documentation](https://onnxruntime.ai/docs/execution-providers/CoreML-ExecutionProvider.html) states that official macOS Python wheels include CoreML support, which may use CPU, GPU and Apple Neural Engine. This is **CoreML**, not PyTorch MPS. Record the provider actually selected, including any CPU fallback.

Documentation and wheel availability do not establish tested Apple Silicon performance, clean installation, output fidelity or acceleration. Those results belong in runtime test receipts. An unavailable Mac or GPU does not prove the compact baseline is the strongest lawful model, and does not justify claiming parity with a temporal or generative model.

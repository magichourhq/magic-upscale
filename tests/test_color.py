"""Bounded SDR matrix/range regressions through the actual media pipeline.

The nearest-neighbor model isolates the RGB/YUV conversion and export path.
Sources are original generated bars and gray ramps, never production media.
FFmpeg creates and independently decodes the tagged controls; no weights,
network, installation or photographic-quality claim is involved.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import threading

import av
import numpy as np
import pytest

from magic_upscale.app import FrameReader
from magic_upscale.media import MediaError, Settings, probe, process_video


WIDTH, HEIGHT, FRAMES = 256, 128, 16
COLOR_CASES = [
    pytest.param("bt709", "bt709", 1, "tv", 1, id="bt709-limited"),
    pytest.param("bt709", "bt709", 1, "pc", 2, id="bt709-full"),
    pytest.param("smpte170m", "smpte170m", 6, "tv", 1, id="bt601-limited"),
    pytest.param("smpte170m", "smpte170m", 6, "pc", 2, id="bt601-full"),
]


class NearestModel:
    def __init__(self):
        self.first_rgb = None

    def enhance(self, rgb, preset, scale, cancel=None):
        if self.first_rgb is None:
            self.first_rgb = rgb.copy()
        return np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)


def ffmpeg(*arguments, input=None):
    executable = shutil.which("ffmpeg")
    if executable is None:
        pytest.skip("Existing FFmpeg is required for independent SDR color controls")
    return subprocess.run(
        [executable, "-hide_banner", "-loglevel", "error", "-threads", "2", "-filter_threads", "2", *map(str, arguments)],
        input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=45,
    ).stdout


def known_bars():
    image = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
    colors = [(0, 0, 0), (255, 255, 255), (230, 20, 20), (20, 230, 20),
              (20, 20, 230), (230, 230, 20), (20, 230, 230), (230, 20, 230)]
    for index, color in enumerate(colors):
        image[:80, index * 32:(index + 1) * 32] = color
    image[80:] = np.arange(256, dtype=np.uint8)[None, :, None]
    return image


def make_source(path: Path, matrix, transfer, color_range, *, tagged=True, audio=False):
    pixels = np.repeat(known_bars()[None], FRAMES, axis=0)
    inputs = ["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{WIDTH}x{HEIGHT}", "-framerate", "16", "-i", "pipe:0"]
    if audio:
        inputs.extend(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1"])
    mapping = ["-map", "0:v:0"]
    if audio:
        mapping.extend(["-map", "1:a:0", "-c:a", "aac", "-b:a", "64k"])
    ffmpeg(*inputs, *mapping,
        "-vf", f"scale=in_range=pc:out_range={color_range}:out_color_matrix={matrix}",
        "-frames:v", str(FRAMES), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "0", "-bf", "0", "-threads", "2",
        "-pix_fmt", "yuv420p", "-colorspace", matrix if tagged else "unspecified",
        "-color_primaries", transfer if tagged else "unspecified", "-color_trc", transfer if tagged else "unspecified",
        "-color_range", color_range if tagged else "unknown", "-y", path, input=pixels.tobytes(),
    )


def independent_rgb(path: Path, matrix, color_range, width, height):
    payload = ffmpeg(
        "-i", path, "-map", "0:v:0", "-vf", f"scale=in_color_matrix={matrix}:in_range={color_range}:out_range=pc",
        "-pix_fmt", "rgb24", "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1",
    )
    assert len(payload) == FRAMES * width * height * 3, "Decoded frame count or raster changed"
    return np.frombuffer(payload, dtype=np.uint8).reshape(FRAMES, height, width, 3)


def stream_color(path):
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        context = stream.codec_context
        return {key: int(getattr(context, key)) for key in ("colorspace", "color_range", "color_primaries", "color_trc")}


@pytest.mark.parametrize("matrix,transfer,color_code,color_range,range_code", COLOR_CASES)
def test_sdr_matrix_and_range_survive_real_export(tmp_path, matrix, transfer, color_code, color_range, range_code):
    source, output = tmp_path / "source.mp4", tmp_path / "restored.mp4"
    make_source(source, matrix, transfer, color_range)
    expected_tags = {"colorspace": color_code, "color_range": range_code,
                     "color_primaries": color_code, "color_trc": color_code}
    assert stream_color(source) == expected_tags, "Generated source did not carry the requested control metadata"
    control = independent_rgb(source, matrix, color_range, WIDTH, HEIGHT)
    # Validate the independent control before using it to judge the app. Sample
    # constant interiors, away from chroma-subsampled bar boundaries.
    original = known_bars()
    for index in range(8):
        x = index * 32 + 16
        assert np.max(np.abs(control[:, 32:48, x - 8:x + 8].astype(np.int16) - original[None, 32:48, x - 8:x + 8])) <= 4
    model = NearestModel()
    receipt = process_video(source, output, Settings(scale=2, threads=2), model, threading.Event(), None)
    assert receipt["frames"] == FRAMES
    assert receipt["validation"]["timing_preserved"]
    assert receipt["validation"]["color_metadata_matches_resolved_settings"]
    assert receipt["color"]["source_declared"] == expected_tags
    assert receipt["color"]["resolved_output_tags"] == expected_tags
    assert receipt["color"]["assumptions"] == []
    assert stream_color(output) == expected_tags, "Export metadata changed the SDR matrix/range/transfer/primaries"
    # Check the neural model's RGB input separately. Two opposite conversion
    # mistakes must not cancel numerically and hide an incorrect inference input.
    for index in range(8):
        x = index * 32 + 16
        delta = model.first_rgb[32:48, x - 8:x + 8].astype(np.int16) - control[0, 32:48, x - 8:x + 8].astype(np.int16)
        assert np.max(np.abs(delta)) <= 3, {"inference_rgb_input_chip": index, "max_absolute_channel_error": int(np.max(np.abs(delta)))}
    actual = independent_rgb(output, matrix, color_range, WIDTH * 2, HEIGHT * 2)
    nearest_control = np.repeat(np.repeat(control, 2, axis=1), 2, axis=2)
    # CRF18 and 4:2:0 export need not be bit-identical. A constant-chip mean
    # channel shift >5 code values is materially larger than the tolerated
    # quantization and reveals a wrong YUV matrix or range interpretation.
    chip_shifts = []
    for index in range(8):
        x = index * 64 + 32
        area = (slice(None), slice(64, 96), slice(x - 16, x + 16), slice(None))
        delta = actual[area].astype(np.int16) - nearest_control[area].astype(np.int16)
        chip_shifts.append(np.mean(delta, axis=(0, 1, 2)).tolist())
    largest_chip_shift = float(np.max(np.abs(chip_shifts)))
    assert largest_chip_shift <= 5, {"largest_mean_channel_shift": largest_chip_shift, "per_chip_rgb_shift": chip_shifts}
    # Gray ramp catches lifted blacks, crushed whites and contrast/range
    # remapping while avoiding the boundary with the colored upper half.
    gray_error = np.abs(actual[:, 208:240].astype(np.int16) - nearest_control[:, 208:240].astype(np.int16))
    assert float(np.mean(gray_error)) <= 3, {"gray_mean_absolute_rgb_error": float(np.mean(gray_error))}
    assert np.percentile(gray_error, 99) <= 6
    # Playback must use the same explicit decoding interpretation as inference.
    reader = FrameReader(source)
    try:
        displayed = reader.frame_at(0)
    finally:
        reader.close()
    for index in range(8):
        x = index * 32 + 16
        assert np.max(np.abs(displayed[32:48, x - 8:x + 8].astype(np.int16) - control[0, 32:48, x - 8:x + 8])) <= 3


def test_untagged_sdr_assumptions_are_recorded_before_audio_header(tmp_path):
    source, output = tmp_path / "untagged-with-audio.mp4", tmp_path / "restored.mp4"
    make_source(source, "smpte170m", "smpte170m", "tv", tagged=False, audio=True)
    assert stream_color(source)["colorspace"] == 2
    receipt = process_video(source, output, Settings(scale=2, threads=2), NearestModel(), threading.Event(), None)
    assert receipt["color"]["source_declared"]["colorspace"] == 2
    assert receipt["color"]["matrix"] == "BT.601"
    assert receipt["color"]["range"] == "limited"
    assert any("unspecified" in note for note in receipt["color"]["assumptions"])
    assert receipt["color"]["resolved_output_tags"]["colorspace"] == 5
    assert stream_color(output)["colorspace"] == 5
    assert receipt["validation"]["color_metadata_matches_resolved_settings"]
    assert receipt["validation"]["audio_bitstream_preserved"]
    assert len(receipt["validation"]["audio"]) == 1


def test_unsupported_matrix_is_rejected_before_enhancement(tmp_path):
    source, output = tmp_path / "fcc.mp4", tmp_path / "restored.mp4"
    make_source(source, "fcc", "bt709", "tv")
    model = NearestModel()
    with pytest.raises(MediaError, match="Unsupported SDR YUV matrix code 4"):
        probe(source)
    with pytest.raises(MediaError, match="Unsupported SDR YUV matrix code 4"):
        process_video(source, output, Settings(), model, threading.Event(), None)
    assert model.first_rgb is None
    assert not output.exists()
    assert not list(tmp_path.glob(".*.partial-*"))

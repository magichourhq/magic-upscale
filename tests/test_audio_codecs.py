"""Decoded preservation across every declared audio codec/container route.

All media is generated here: tiny VFR graphics and distinct stereo sine tones.
The nearest-neighbor stub isolates muxing/audio from neural inference. The
independent decoder helper compares exact PCM bits, layouts, sample counts and
decoded-frame PTS, including codec priming, padding and positive edit offsets.
No raw PCM file, customer media, installation or network access is involved.
"""
from __future__ import annotations

from fractions import Fraction
import hashlib
from pathlib import Path
import threading

import av
import numpy as np
import pytest

from magic_upscale.media import Settings, process_video
from scripts.verify_decoded_audio import compare


SAMPLE_RATE = 48_000
SAMPLE_COUNT = 17_777  # Deliberately not aligned to AAC/MP3/AC3/ALAC blocks.
VIDEO_PTS_MS = (0, 40, 120, 160, 280, 320, 440, 480)
CASES = [
    pytest.param("aac", ".mp4", ("aac",), id="mp4-aac"),
    pytest.param("mp3", ".mp4", ("libmp3lame", "mp3", "libshine"), id="mp4-mp3"),
    pytest.param("alac", ".mp4", ("alac",), id="mp4-alac"),
    pytest.param("ac3", ".mp4", ("ac3",), id="mp4-ac3"),
    pytest.param("eac3", ".mp4", ("eac3",), id="mp4-eac3"),
    pytest.param("pcm_s16le", ".mov", ("pcm_s16le",), id="mov-pcm-s16le"),
    pytest.param("pcm_s24le", ".mov", ("pcm_s24le",), id="mov-pcm-s24le"),
    pytest.param("pcm_s32le", ".mov", ("pcm_s32le",), id="mov-pcm-s32le"),
    pytest.param("pcm_f32le", ".mov", ("pcm_f32le",), id="mov-pcm-f32le"),
]


class NearestModel:
    def enhance(self, rgb, preset, scale, cancel=None):
        return np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)


def available_encoder(names):
    for name in names:
        try:
            return av.codec.Codec(name, "w")
        except av.codec.codec.UnknownCodecError:
            pass
    pytest.skip("Audio fixture encoder genuinely unavailable: " + ", ".join(names))


def frame_data(offset, count, format_name):
    instant = (np.arange(count, dtype=np.float64) + offset) / SAMPLE_RATE
    # Distinct channels detect a channel swap or accidental downmix. A short
    # non-block-aligned signal makes padding/edit-list mistakes observable.
    channels = np.stack([0.21 * np.sin(2 * np.pi * 440 * instant),
                         0.13 * np.sin(2 * np.pi * 733 * instant + 0.37)])
    if format_name.startswith("flt"):
        values = channels.astype(np.float32)
    elif format_name.startswith("s16"):
        values = np.rint(channels * 32767).astype(np.int16)
    elif format_name.startswith("s32"):
        values = np.rint(channels * 2147483647).astype(np.int32)
    else:
        raise AssertionError("Unexpected encoder input format: " + format_name)
    if not av.AudioFormat(format_name).is_planar:
        values = np.ascontiguousarray(values.T).reshape(1, count * 2)
    return values


def make_control(path: Path, encoder, audio_start_samples: int):
    try:
        av.codec.Codec("libx264", "w")
    except av.codec.codec.UnknownCodecError:
        pytest.skip("Video fixture encoder genuinely unavailable: libx264")
    supported = {item.name for item in encoder.audio_formats}
    format_name = next((name for name in ("fltp", "s16p", "s32p", "flt", "s16", "s32") if name in supported), None)
    assert format_name is not None, (encoder.name, supported)
    with av.open(str(path), "w") as container:
        video = container.add_stream("libx264", rate=25)
        video.width, video.height, video.pix_fmt = 48, 32, "yuv420p"
        video.time_base = video.codec_context.time_base = Fraction(1, 1000)
        video.codec_context.thread_count = 1
        video.options = {"bf": "0", "preset": "ultrafast", "crf": "15"}
        audio = container.add_stream(encoder.name, rate=SAMPLE_RATE)
        audio.layout = "stereo"
        audio.codec_context.format = format_name
        audio.codec_context.time_base = Fraction(1, SAMPLE_RATE)
        audio.codec_context.thread_count = 1
        if encoder.name in {"aac", "libmp3lame", "libshine", "ac3", "eac3"}:
            audio.bit_rate = 128_000
        audio.codec_context.open()
        packets = []
        for index, pts in enumerate(VIDEO_PTS_MS):
            rgb = np.empty((32, 48, 3), np.uint8)
            rgb[:] = (index * 23, 170 - index * 11, 40 + index * 17)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = pts, Fraction(1, 1000)
            packets.extend(video.encode(frame))
        packets.extend(video.encode(None))
        block = audio.codec_context.frame_size or 1024
        for offset in range(0, SAMPLE_COUNT, block):
            count = min(block, SAMPLE_COUNT - offset)
            frame = av.AudioFrame.from_ndarray(frame_data(offset, count, format_name),
                                              format=format_name, layout="stereo")
            frame.sample_rate = SAMPLE_RATE
            frame.pts, frame.time_base = audio_start_samples + offset, Fraction(1, SAMPLE_RATE)
            packets.extend(audio.encode(frame))
        packets.extend(audio.encode(None))
        assert packets and all(packet.dts is not None and packet.time_base is not None for packet in packets)
        # Realistic interleaving includes encoder-priming packets before t=0.
        packets.sort(key=lambda packet: (packet.dts * Fraction(packet.time_base), packet.stream.index))
        for packet in packets:
            container.mux(packet)


def video_timeline(path):
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 1
        frames = [(frame.pts * Fraction(frame.time_base), frame.duration * Fraction(frame.time_base))
                  for frame in container.decode(stream)]
    return frames


@pytest.mark.parametrize("codec,suffix,encoders", CASES)
@pytest.mark.parametrize("audio_start_samples", [0, 12_000], ids=["encoder-priming", "positive-audio-offset"])
def test_declared_audio_codec_preserves_decoded_pcm_and_timing(tmp_path, codec, suffix, encoders,
                                                             audio_start_samples, record_property):
    encoder = available_encoder(encoders)
    source, output = tmp_path / ("source" + suffix), tmp_path / ("restored" + suffix)
    make_control(source, encoder, audio_start_samples)
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    before = video_timeline(source)
    assert len(before) == len(VIDEO_PTS_MS)
    assert len({right[0] - left[0] for left, right in zip(before, before[1:])}) > 1
    receipt = process_video(source, output, Settings(scale=2, threads=1), NearestModel(), threading.Event(), None)
    # This decoder read is independent of the media pipeline's packet receipt.
    decoded = compare(source, output)
    record_property("audio_codec", codec)
    record_property("fixture_encoder", encoder.name)
    record_property("audio_start_samples", audio_start_samples)
    record_property("independent_decoded_audio_comparison", decoded)
    assert len(decoded["source_audio"]) == 1
    original = decoded["source_audio"][0]
    # Decoder implementation names may differ from the codec family (for
    # example mp3float is the MP3 decoder). The independent comparison below
    # still requires the exact source/output decoder names and PCM to match.
    assert av.codec.Codec(original["codec"], "r").canonical_name == codec
    assert original["layout"] == "stereo" and original["channel_order"] == ["FL", "FR"]
    assert original["sample_rate"] == SAMPLE_RATE and original["samples_per_channel"] > 0
    assert original["decoded_frames"] > 0 and len(original["interleaved_pcm_sha256"]) == 64
    assert decoded["passed"], decoded["differences"]
    assert all(decoded["checks"].values())
    assert video_timeline(output) == before
    assert receipt["validation"]["audio_bitstream_preserved"]
    assert receipt["validation"]["timing_preserved"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_sha
    assert not list(tmp_path.glob(".*.partial-*"))

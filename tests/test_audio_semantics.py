"""Preserve track language, labels and selection flags independently of PCM.

Tiny self-generated two-track controls exercise nondefault selections. The
nearest-neighbor stub isolates media export, and a separate decoder verifies
that preserving metadata does not change either track's PCM or timestamps.
"""
from __future__ import annotations

from fractions import Fraction
import hashlib
from pathlib import Path
import threading

import av
import numpy as np
import pytest

from magic_upscale.media import MediaError, Settings, process_video
from scripts.verify_decoded_audio import compare


LANGUAGES = ("eng", "fra")
LABELS = ("English commentary", "French main")


class NearestModel:
    def enhance(self, rgb, preset, scale, cancel=None):
        return np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)


def require_encoder(name):
    try:
        return av.codec.Codec(name, "w")
    except av.codec.codec.UnknownCodecError:
        pytest.skip("Audio semantics fixture encoder genuinely unavailable: " + name)


def make_control(path: Path, encoder_name: str, dispositions):
    require_encoder("libx264")
    require_encoder(encoder_name)
    pcm = encoder_name == "pcm_s16le"
    # Matroska stores a literal title. MP4/MOV expose the track label as a
    # handler name; their muxer omits a literal per-track title.
    matroska = path.suffix == ".mkv"
    options = {} if matroska else {"movflags": "+faststart", "avoid_negative_ts": "disabled"}
    with av.open(str(path), "w", options=options) as container:
        video = container.add_stream("libx264", rate=25)
        video.width, video.height, video.pix_fmt = 48, 32, "yuv420p"
        video.time_base = video.codec_context.time_base = Fraction(1, 1000)
        video.codec_context.thread_count = 1
        video.options = {"bf": "0", "preset": "ultrafast", "crf": "15"}
        audio = []
        for language, label, disposition in zip(LANGUAGES, LABELS, dispositions):
            stream = container.add_stream(encoder_name, rate=48_000)
            stream.layout = "stereo"
            stream.codec_context.format = "s16" if pcm else "fltp"
            stream.codec_context.time_base = Fraction(1, 48_000)
            stream.codec_context.thread_count = 1
            stream.metadata.update(language=language)
            stream.metadata["title" if matroska else "handler_name"] = label
            stream.disposition = disposition
            audio.append(stream)
        packets = []
        for index in range(6):
            rgb = np.full((32, 48, 3), (index * 20, 100, 50), np.uint8)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = index * 40, Fraction(1, 1000)
            packets.extend(video.encode(frame))
        packets.extend(video.encode(None))
        # PCM packets align to 20 ms so Matroska's millisecond time base can
        # represent every packet exactly; AAC includes its normal priming.
        block = 960 if pcm else 1024
        for ordinal, stream in enumerate(audio):
            for offset in range(0, 9600, block):
                count = min(block, 9600 - offset)
                instant = (np.arange(count) + offset) / 48_000
                values = np.stack([
                    0.2 * np.sin(2 * np.pi * (440 + ordinal * 110) * instant),
                    0.1 * np.sin(2 * np.pi * (733 + ordinal * 110) * instant),
                ])
                if pcm:
                    values = np.rint(values.T * 32767).astype(np.int16).reshape(1, count * 2)
                else:
                    values = values.astype(np.float32)
                frame = av.AudioFrame.from_ndarray(values, format="s16" if pcm else "fltp", layout="stereo")
                frame.sample_rate = 48_000
                frame.pts, frame.time_base = offset, Fraction(1, 48_000)
                packets.extend(stream.encode(frame))
            packets.extend(stream.encode(None))
        assert all(packet.dts is not None and packet.time_base is not None for packet in packets)
        packets.sort(key=lambda packet: (packet.dts * Fraction(packet.time_base), packet.stream.index))
        for packet in packets:
            container.mux(packet)


def semantics(path):
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        return [{"language": stream.metadata.get("language"),
                 "label": stream.metadata.get("handler_name") or stream.metadata.get("title"),
                 "disposition": stream.disposition.value,
                 "metadata": dict(stream.metadata)} for stream in container.streams.audio]


def export(source, output):
    return process_video(source, output, Settings(scale=2, threads=1), NearestModel(), threading.Event(), None)


@pytest.mark.parametrize("source_suffix,output_suffix,encoder,flags", [
    pytest.param(".mp4", ".mp4", "aac", (64, 1), id="mp4-aac-forced-and-second-default"),
    pytest.param(".mov", ".mov", "aac", (0, 1), id="mov-aac-second-default"),
    pytest.param(".mkv", ".mov", "pcm_s16le", (0, 1), id="mkv-titles-to-mov-handler-labels"),
])
def test_track_labels_language_and_selection_survive_export(tmp_path, source_suffix, output_suffix,
                                                          encoder, flags, record_property):
    source, output = tmp_path / ("source" + source_suffix), tmp_path / ("restored" + output_suffix)
    make_control(source, encoder, flags)
    original_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    before = semantics(source)
    # Assert what the source actually contains, rather than assuming the
    # generating muxer accepted metadata or selection flags.
    assert [track["language"] for track in before] == list(LANGUAGES)
    assert [track["label"] for track in before] == list(LABELS)
    assert [track["disposition"] for track in before] == list(flags)
    if source_suffix == ".mkv":
        assert all(track["metadata"].get("title") == label for track, label in zip(before, LABELS))
        assert all("handler_name" not in track["metadata"] for track in before)
    receipt = export(source, output)
    after = semantics(output)
    assert [track["language"] for track in after] == list(LANGUAGES)
    assert [track["metadata"].get("handler_name") for track in after] == list(LABELS)
    assert [track["disposition"] for track in after] == list(flags)
    decoded = compare(source, output)
    record_property("source_audio_semantics", before)
    record_property("output_audio_semantics", after)
    record_property("independent_decoded_audio_comparison", decoded)
    assert decoded["passed"], decoded["differences"]
    assert all(decoded["checks"].values())
    assert receipt["validation"]["audio_bitstream_preserved"]
    assert receipt["validation"]["timing_preserved"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_sha
    assert not list(tmp_path.glob(".*.partial-*"))


def test_unrepresentable_mov_audio_flags_cannot_be_silently_lost(tmp_path):
    source, output = tmp_path / "forced-source.mkv", tmp_path / "restored.mov"
    flags = (64, 1)
    make_control(source, "pcm_s16le", flags)
    before = semantics(source)
    assert [track["disposition"] for track in before] == list(flags)
    original_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    # Probe the actual target muxer with the same codec. Current MOV drops a
    # forced flag even when explicitly assigned. A future muxer that can
    # represent it may export successfully, but must preserve it exactly.
    capability = tmp_path / "mov-flag-capability.mov"
    make_control(capability, "pcm_s16le", flags)
    representable = [track["disposition"] for track in semantics(capability)] == list(flags)
    if representable:
        export(source, output)
        assert [track["disposition"] for track in semantics(output)] == list(flags)
        decoded = compare(source, output)
        assert decoded["passed"], decoded["differences"]
    else:
        with pytest.raises(MediaError, match="(?i)audio"):
            export(source, output)
        assert not output.exists()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_sha
    assert not list(tmp_path.glob(".*.partial-*"))

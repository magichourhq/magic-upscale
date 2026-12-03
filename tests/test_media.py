from fractions import Fraction
import hashlib
from pathlib import Path
import threading

import av
import numpy as np
import pytest

from magic_upscale.media import CancelledError, MediaError, Settings, probe, process_video


class NearestModel:
    def enhance(self, rgb, preset, scale, cancel=None):
        return np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)


def make_fixture(path: Path, audio=True, hdr=False):
    """Self-generated video with irregular presentation intervals and AAC tone."""
    with av.open(str(path), "w") as container:
        video = container.add_stream("libx264", rate=25)
        video.width, video.height, video.pix_fmt = 48, 32, "yuv420p"
        video.time_base = video.codec_context.time_base = Fraction(1, 1000)
        video.options = {"bf": "0", "preset": "ultrafast", "crf": "15"}
        if hdr:
            video.codec_context.color_trc = 18
            video.codec_context.color_primaries = 9
        sounds = [container.add_stream("aac", rate=48000) for _ in range(int(audio))]
        for sound in sounds:
            sound.layout = "mono"
        for index, pts in enumerate([0, 40, 120, 160, 280, 320, 440, 480]):
            pixels = np.zeros((32, 48, 3), np.uint8)
            pixels[:, index: index + 12] = [220, 100, 40]
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            frame.pts, frame.time_base = pts, Fraction(1, 1000)
            for packet in video.encode(frame):
                container.mux(packet)
        for packet in video.encode(None):
            container.mux(packet)
        for sound in sounds:
            for offset in range(0, 24000, 1024):
                count = min(1024, 24000 - offset)
                samples = (0.1 * np.sin((np.arange(count) + offset) * 2 * np.pi * 440 / 48000)).astype(np.float32)[None, :]
                frame = av.AudioFrame.from_ndarray(samples, format="fltp", layout="mono")
                frame.sample_rate, frame.pts, frame.time_base = 48000, offset, Fraction(1, 48000)
                for packet in sound.encode(frame):
                    container.mux(packet)
            for packet in sound.encode(None):
                container.mux(packet)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def times(path):
    with av.open(str(path)) as container:
        return [frame.pts * frame.time_base for frame in container.decode(video=0)]


def durations(path):
    with av.open(str(path)) as container:
        return [frame.duration * frame.time_base for frame in container.decode(video=0)]


def test_vfr_and_audio_are_preserved(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "upscaled.mp4"
    make_fixture(source)
    original = digest(source)
    events = []
    receipt = process_video(source, output, Settings(), NearestModel(), threading.Event(), events.append)
    assert times(output) == times(source)
    assert durations(output) == durations(source)
    assert len(set(b - a for a, b in zip(times(source), times(source)[1:]))) > 1
    assert digest(source) == original
    assert probe(output)["width"] == 96
    assert receipt["validation"]["audio_bitstream_preserved"]
    assert receipt["validation"]["audio"][0]["timeline"]["count"] > 0
    assert events[-1]["phase"] == "complete"
    assert not list(tmp_path.glob("*.partial-*"))


def test_never_overwrites_existing_destination_or_alias(tmp_path):
    source = tmp_path / "source.mp4"
    make_fixture(source, audio=False)
    original = digest(source)
    for output in [source, tmp_path / "alias.mp4", tmp_path / "existing.mp4"]:
        if output.name == "alias.mp4":
            output.symlink_to(source)
        elif output.name == "existing.mp4":
            output.write_bytes(b"existing")
        before = digest(output)
        with pytest.raises(MediaError, match="already exists"):
            process_video(source, output, Settings(), NearestModel(), threading.Event(), None)
        assert digest(output) == before
    assert digest(source) == original


def test_cancel_cleans_staging_and_preserves_original(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "out.mp4"
    make_fixture(source)
    original = digest(source)
    cancel = threading.Event()

    class CancelModel(NearestModel):
        def enhance(self, *args, **kwargs):
            cancel.set()
            return super().enhance(*args, **kwargs)

    with pytest.raises(CancelledError):
        process_video(source, output, Settings(), CancelModel(), cancel, None)
    assert not output.exists()
    assert digest(source) == original
    assert not list(tmp_path.glob(".*.partial-*"))


def test_invalid_input_and_container_are_actionable(tmp_path):
    invalid = tmp_path / "invalid.mp4"
    invalid.write_bytes(b"not a video")
    with pytest.raises(MediaError, match="Cannot import"):
        probe(invalid)
    with pytest.raises(MediaError, match="source file cannot be opened"):
        probe(tmp_path / "missing.mp4")
    source = tmp_path / "source.mp4"
    make_fixture(source, audio=False)
    with pytest.raises(MediaError, match=".mp4 or .mov"):
        process_video(source, tmp_path / "out.mkv", Settings(), NearestModel(), threading.Event(), None)


def test_destination_created_during_processing_is_never_overwritten(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "out.mp4"
    make_fixture(source, audio=False)

    class RaceModel(NearestModel):
        def enhance(self, *args, **kwargs):
            output.write_bytes(b"user file")
            return super().enhance(*args, **kwargs)

    with pytest.raises(MediaError, match="appeared during processing"):
        process_video(source, output, Settings(), RaceModel(), threading.Event(), None)
    assert output.read_bytes() == b"user file"
    assert not list(tmp_path.glob(".*.partial-*"))


def test_preview_retains_source_timeline_and_audio(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "preview.mp4"
    make_fixture(source)
    receipt = process_video(source, output, Settings(scale=1), NearestModel(), threading.Event(), None,
                            preview_seconds=0.3)
    assert times(output) == [t for t in times(source) if t < Fraction(3, 10)]
    assert receipt["validation"]["audio_bitstream_preserved"]


def test_all_audio_tracks_are_copied(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "out.mp4"
    make_fixture(source, audio=2)
    receipt = process_video(source, output, Settings(), NearestModel(), threading.Event(), None)
    assert len(receipt["validation"]["audio"]) == 2
    assert len(probe(output)["audio"]) == 2


def test_hdr_is_rejected_before_enhancement(tmp_path):
    source, output = tmp_path / "hdr.mp4", tmp_path / "out.mp4"
    make_fixture(source, audio=False, hdr=True)
    with pytest.raises(MediaError, match="HDR/wide-gamut"):
        probe(source)
    with pytest.raises(MediaError, match="HDR/wide-gamut"):
        process_video(source, output, Settings(), NearestModel(), threading.Event(), None)
    assert not output.exists()


def test_invalid_model_output_is_not_committed(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "out.mp4"
    make_fixture(source, audio=False)

    class BadModel:
        def enhance(self, rgb, preset, scale, cancel=None):
            return rgb

    with pytest.raises(MediaError, match="invalid RGB frame"):
        process_video(source, output, Settings(), BadModel(), threading.Event(), None)
    assert not output.exists()
    assert not list(tmp_path.glob(".*.partial-*"))


@pytest.mark.parametrize("name", ["cgi-face.mp4", "compressed-phone.mp4", "synthetic-product-text.mp4"])
def test_frozen_bframe_fixtures_preserve_exact_presentation_timing_and_sar(tmp_path, name):
    fixture = Path(__file__).resolve().parents[2] / "fixtures" / "frozen" / name
    if not fixture.exists():
        pytest.skip("Task's frozen rights-cleared fixtures are not present in this checkout.")
    output = tmp_path / name
    receipt = process_video(fixture, output, Settings(), NearestModel(), threading.Event(), None)
    assert times(output) == times(fixture)
    with av.open(str(fixture)) as source_container, av.open(str(output)) as output_container:
        source, observed = source_container.streams.video[0], output_container.streams.video[0]
        assert (source.sample_aspect_ratio or Fraction(1, 1)) == (observed.sample_aspect_ratio or Fraction(1, 1))
        assert (source.start_time + source.duration) * source.time_base == (observed.start_time + observed.duration) * observed.time_base
    assert receipt["validation"]["timing_preserved"]
    assert receipt["validation"]["audio_bitstream_preserved"]

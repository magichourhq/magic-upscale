"""Presentation-clock regressions with self-generated delayed-video media."""
from fractions import Fraction
import threading

import av
import numpy as np
import pytest

from magic_upscale.app import FrameReader
from magic_upscale.media import Settings, process_video
from scripts.verify_decoded_audio import compare, decoded_audio


def make_offset_movie(path, video_delay_ms=500, audio_starts=(0, 6000)):
    points = [video_delay_ms + offset for offset in [0, 40, 120, 200, 440, 520]]
    with av.open(str(path), "w") as out:
        video = out.add_stream("libx264", rate=25)
        video.width, video.height, video.pix_fmt = 48, 32, "yuv420p"
        video.time_base = video.codec_context.time_base = Fraction(1, 1000)
        video.codec_context.thread_count = 2
        video.options = {"bf": "0", "preset": "ultrafast", "crf": "15"}
        audio_streams = [out.add_stream("aac", rate=48000) for _ in audio_starts]
        for index, audio in enumerate(audio_streams):
            audio.layout = "mono" if index == 0 else "stereo"
            audio.codec_context.thread_count = 2
        for index, pts in enumerate(points):
            rgb = np.full((32, 48, 3), 35 + index * 35, np.uint8)
            rgb[:, 8:16, 1] = 230 - index * 20
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = pts, Fraction(1, 1000)
            for packet in video.encode(frame):
                out.mux(packet)
        for packet in video.encode(None):
            out.mux(packet)
        for index, audio in enumerate(audio_streams):
            # Independent tracks have different layouts and presentation starts.
            for offset in range(0, 52800, 1024):
                count = min(1024, 52800 - offset)
                samples = (0.1 * np.sin((np.arange(count) + offset) * 2 * np.pi * (440 + index * 220) / 48000)).astype(np.float32)[None]
                if index:
                    samples = np.concatenate([samples, samples * 0.6], axis=0)
                frame = av.AudioFrame.from_ndarray(samples, format="fltp", layout="mono" if index == 0 else "stereo")
                frame.pts, frame.time_base, frame.sample_rate = offset + audio_starts[index], Fraction(1, 48000), 48000
                for packet in audio.encode(frame):
                    out.mux(packet)
            for packet in audio.encode(None):
                out.mux(packet)
    with av.open(str(path)) as source:
        stream = source.streams.video[0]
        frames = {frame.pts * frame.time_base: frame.to_ndarray(format="rgb24") for frame in source.decode(video=0)}
        endpoint = (stream.start_time + stream.duration) * stream.time_base
    return path, frames, endpoint


@pytest.fixture
def delayed_video(tmp_path):
    result = make_offset_movie(tmp_path / "audio-first-vfr.mp4")
    with av.open(str(result[0])) as source:
        stream = source.streams.video[0]
        assert stream.start_time * stream.time_base == Fraction(1, 2)
        assert source.start_time == 0
    return result


def test_video_duration_includes_its_delay_on_the_container_clock(delayed_video):
    path, _, endpoint = delayed_video
    reader = FrameReader(path)
    try:
        assert reader.duration + 0.000001 >= float(endpoint)
    finally:
        reader.close()


def test_delayed_video_does_not_show_future_motion_before_first_pts(delayed_video):
    path, _, _ = delayed_video
    reader = FrameReader(path)
    try:
        assert reader.frame_at(0) is None
        assert reader.frame_at(0.25) is None
    finally:
        reader.close()


def test_video_sampling_uses_container_time_instead_of_rebasing_video(delayed_video):
    path, expected, _ = delayed_video
    reader = FrameReader(path)
    try:
        for instant in (Fraction(1, 2), Fraction(31, 50), Fraction(47, 50)):
            actual = reader.frame_at(float(instant))
            difference = np.abs(actual.astype(np.int16) - expected[instant].astype(np.int16))
            assert float(difference.mean()) < 2, f"At container time {instant}, video was sampled from the wrong presentation instant."
    finally:
        reader.close()


def test_next_frame_time_retains_delayed_vfr_presentation_times(delayed_video):
    path, expected, _ = delayed_video
    reader = FrameReader(path)
    try:
        reader.frame_at(0)
        observed = []
        while (instant := reader.next_frame_time()) is not None:
            observed.append(instant)
            reader.frame_at(instant)
        assert observed == pytest.approx([float(instant) for instant in expected], abs=0.000001)
    finally:
        reader.close()


class NearestModel:
    def enhance(self, rgb, preset, scale, cancel=None):
        return np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)


def test_full_export_preserves_video_delay_and_all_decoded_audio_tracks(delayed_video, tmp_path):
    source, expected_frames, endpoint = delayed_video
    output = tmp_path / "verified-offset-export.mp4"
    receipt = process_video(source, output, Settings(), NearestModel(), threading.Event(), None)
    result = compare(source, output)
    assert result["passed"], result
    assert len(result["source_audio"]) == len(result["output_audio"]) == 2
    assert [track["layout"] for track in result["source_audio"]] == ["mono", "stereo"]
    assert result["source_audio"][0]["first_frame_pts"] != result["source_audio"][1]["first_frame_pts"]
    with av.open(str(output)) as exported:
        video = exported.streams.video[0]
        assert video.start_time * video.time_base == Fraction(1, 2)
        assert (video.start_time + video.duration) * video.time_base == endpoint
        observed_pts = [frame.pts * frame.time_base for frame in exported.decode(video=0)]
    assert observed_pts == list(expected_frames)
    assert receipt["validation"]["timing_preserved"]
    assert receipt["validation"]["audio_bitstream_preserved"]


def test_preview_prefix_is_not_claimed_pcm_equivalent_to_the_full_source(delayed_video, tmp_path):
    source, _, _ = delayed_video
    preview = tmp_path / "offset-preview.mp4"
    receipt = process_video(source, preview, Settings(), NearestModel(), threading.Event(), None, preview_seconds=0.2)
    assert receipt["preview_seconds"] == 0.2
    result = compare(source, preview)
    assert not result["passed"]
    assert not result["checks"]["decoded_pcm_identical"]
    assert all(before["samples_per_channel"] > after["samples_per_channel"]
               for before, after in zip(result["source_audio"], result["output_audio"]))


def test_decoded_audio_retains_only_aggregate_hashes_and_timing(delayed_video):
    source, _, _ = delayed_video
    tracks = decoded_audio(source)
    assert len(tracks) == 2
    for track in tracks:
        assert track["samples_per_channel"] > 0
        assert len(track["interleaved_pcm_sha256"]) == 64
        assert len(track["frame_timestamps_sha256"]) == 64
        assert all(not isinstance(value, np.ndarray) for value in track.values())


@pytest.mark.parametrize("video_delay_ms,audio_delay_samples", [(0, 24000), (1000, 60000)])
def test_full_export_preserves_audio_after_video_and_nonzero_container_origin(tmp_path, video_delay_ms, audio_delay_samples):
    source, expected, endpoint = make_offset_movie(tmp_path / "source.mp4", video_delay_ms,
                                                   (audio_delay_samples, audio_delay_samples + 6000))
    output = tmp_path / "export.mp4"
    process_video(source, output, Settings(), NearestModel(), threading.Event(), None)
    comparison = compare(source, output)
    assert comparison["passed"], comparison
    with av.open(str(source)) as original, av.open(str(output)) as exported:
        assert original.start_time == exported.start_time
        assert original.duration == exported.duration
        video = exported.streams.video[0]
        assert (video.start_time + video.duration) * video.time_base == endpoint
        assert [frame.pts * frame.time_base for frame in exported.decode(video=0)] == list(expected)


def test_comparison_duration_includes_audio_tail_after_the_video(delayed_video):
    source, _, endpoint = delayed_video
    with av.open(str(source)) as container:
        presentation_duration = container.duration / av.time_base
    assert presentation_duration > float(endpoint)
    reader = FrameReader(source)
    try:
        assert reader.duration == pytest.approx(presentation_duration, abs=0.000001)
    finally:
        reader.close()

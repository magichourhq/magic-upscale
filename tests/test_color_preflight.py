"""The color header preflight must not consume an inference frame or commit on cancel."""
from __future__ import annotations

import hashlib
from pathlib import Path
import threading

import av
import numpy as np
import pytest

from magic_upscale import media
from magic_upscale.color import frame_to_rgb


@pytest.fixture
def source():
    path = Path(__file__).resolve().parents[2] / "fixtures/frozen/cgi-face.mp4"
    if not path.is_file():
        pytest.skip("Frozen, rights-cleared task fixture is unavailable")
    return path


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RecordingModel:
    def __init__(self):
        self.frames = []

    def enhance(self, rgb, preset, scale, cancel=None):
        self.frames.append(hashlib.sha256(rgb.tobytes()).hexdigest())
        return np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)


def test_color_preflight_preserves_every_inference_frame_once_in_order(source, tmp_path):
    original_hash = file_hash(source)
    with av.open(str(source), options={"protocol_whitelist": "file"}) as container:
        stream = container.streams.video[0]
        stream.codec_context.thread_count = 1
        expected = [(frame.pts * frame.time_base,
                     hashlib.sha256(frame_to_rgb(frame, stream.codec_context).tobytes()).hexdigest())
                    for frame in container.decode(stream)]
    model = RecordingModel()
    output = tmp_path / "complete.mp4"
    receipt = media.process_video(source, output, media.Settings(scale=1, threads=1), model, threading.Event(), None)
    assert len(expected) == 72
    assert model.frames == [digest for _, digest in expected]
    assert receipt["frames"] == len(expected)
    with av.open(str(output)) as container:
        assert [frame.pts * frame.time_base for frame in container.decode(video=0)] == [instant for instant, _ in expected]
    assert file_hash(source) == original_hash
    assert not list(tmp_path.glob(".*.partial-*"))


@pytest.mark.parametrize("boundary", ["before_preflight", "during_first_decode", "after_preflight"])
def test_cancel_at_color_preflight_boundaries_has_no_staged_or_final_output(source, tmp_path, monkeypatch, boundary):
    original_hash = file_hash(source)
    output = tmp_path / "canceled.mp4"
    cancel = threading.Event()
    model = RecordingModel()
    opened = []
    real_open = av.open

    class PreflightInput:
        def __init__(self, container):
            self.container = container

        def __enter__(self):
            self.container.__enter__()
            return self

        def __exit__(self, *arguments):
            result = self.container.__exit__(*arguments)
            if boundary == "after_preflight":
                cancel.set()
            return result

        def __getattr__(self, name):
            return getattr(self.container, name)

        def decode(self, *arguments, **keywords):
            for frame in self.container.decode(*arguments, **keywords):
                if boundary == "during_first_decode":
                    cancel.set()
                yield frame

    def controlled_open(path, mode="r", **keywords):
        opened.append((str(path), mode))
        assert mode == "r", "Cancellation must be checked before creating output"
        assert len(opened) == 1, "Canceled preflight must not open the processing input"
        return PreflightInput(real_open(path, mode, **keywords))

    monkeypatch.setattr(media.av, "open", controlled_open)
    if boundary == "before_preflight":
        cancel.set()
    with pytest.raises(media.CancelledError, match="Canceled"):
        media.process_video(source, output, media.Settings(scale=1, threads=1), model, cancel, None)
    assert len(opened) == (0 if boundary == "before_preflight" else 1)
    assert model.frames == []
    assert file_hash(source) == original_hash
    assert not output.exists()
    assert not list(tmp_path.iterdir())

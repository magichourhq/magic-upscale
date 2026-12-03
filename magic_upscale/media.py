"""Bounded, offline video processing with verified timing and audio stream copy.

No network resources are opened here. Unsupported media is rejected explicitly
instead of silently losing a track, HDR information, display transform or timing.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from fractions import Fraction
import hashlib
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable

import av
import numpy as np
from av.video.reformatter import VideoReformatter

from .color import ColorError, ColorSpec, apply_output_color, frame_to_rgb, resolve_color, rgb_to_yuv420


class MediaError(RuntimeError):
    """An import, export or media verification failed."""


class CancelledError(MediaError):
    """The caller canceled this attempt; no final output was committed."""


@dataclass(frozen=True)
class Settings:
    scale: int = 2
    preset: str = "Preserve Detail"
    provider: str = "cpu"
    threads: int = 2


_PIXEL_FORMATS = {
    "yuv420p", "yuvj420p", "yuv422p", "yuvj422p", "yuv444p",
    "yuvj444p", "nv12", "nv21", "rgb24", "bgr24", "gray", "gray8",
}
_MP4_AUDIO = {"aac", "mp3", "alac", "ac3", "eac3"}
_MOV_AUDIO = _MP4_AUDIO | {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le"}


def _fraction(value: Any) -> Fraction:
    return Fraction(value.numerator, value.denominator)


def _rat(value: Fraction | None) -> str | None:
    return str(value) if value is not None else None


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError("Canceled. The original is unchanged; retry starts a new attempt.")


def _file_hash(path: Path, cancel: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            _check_cancel(cancel)
            digest.update(chunk)
    return digest.hexdigest()


def _rotation(stream: Any, frame: Any = None) -> float:
    value = stream.metadata.get("rotate", "0")
    try:
        angle = float(value)
    except (TypeError, ValueError):
        raise MediaError("The video has an unsupported rotation tag. Export a baked, upright SDR copy first.")
    if frame is not None:
        angle = float(getattr(frame, "rotation", angle))
    return angle


def _validate_frame(stream: Any, frame: Any) -> None:
    if frame.pts is None or frame.time_base is None:
        raise MediaError("A video frame has no presentation timestamp. Repair the source timeline before importing.")
    if frame.format.name not in _PIXEL_FORMATS:
        raise MediaError(
            f"Unsupported pixel format {frame.format.name}. This build accepts 8-bit SDR video; "
            "convert a separate SDR copy before importing. The original has not been changed."
        )
    if bool(getattr(frame, "interlaced_frame", False)):
        raise MediaError("Interlaced video is unsupported. Deinterlace a separate copy before importing.")
    if _rotation(stream, frame) % 360:
        raise MediaError("Rotated video is unsupported in this build. Bake rotation into a separate upright copy first.")
    if any("DISPLAYMATRIX" in str(item.type).replace("_", "").upper() for item in frame.side_data):
        raise MediaError("A display transform is unsupported. Bake its rotation/mirroring into a separate copy first.")
    # FFmpeg color identifiers: 16 = PQ, 18 = HLG; primaries 9 = BT.2020.
    if int(getattr(frame, "color_trc", 2)) in {16, 18} or int(getattr(frame, "color_primaries", 2)) == 9:
        raise MediaError("HDR/wide-gamut video is unsupported. Create an explicitly tone-mapped SDR copy first.")
    try:
        resolve_color(frame, stream.codec_context)
    except ColorError as exc:
        raise MediaError(str(exc)) from exc


def _validate_streams(container: Any, suffix: str | None = None) -> Any:
    videos = list(container.streams.video)
    if len(videos) != 1:
        raise MediaError(f"Expected exactly one video stream; found {len(videos)}. Select/export one video track first.")
    unsupported = [s.type for s in container.streams if s.type not in {"video", "audio"}]
    if unsupported:
        raise MediaError(
            f"This file contains unsupported tracks ({', '.join(unsupported)}). "
            "Export a separate video/audio-only copy; tracks will never be silently discarded."
        )
    stream = videos[0]
    if int(stream.codec_context.color_trc) in {16, 18} or int(stream.codec_context.color_primaries) == 9:
        raise MediaError("HDR/wide-gamut video is unsupported. Create an explicitly tone-mapped SDR copy first.")
    if stream.time_base is None:
        raise MediaError("The video has no valid time base. Repair the source timeline before importing.")
    sar = stream.sample_aspect_ratio
    if sar is not None and _fraction(sar) <= 0:
        raise MediaError("The source has an invalid pixel aspect ratio. Repair a separate source copy first.")
    if stream.width % 2 or stream.height % 2:
        # Output H.264 yuv420p needs even dimensions. Scale can make these even,
        # but refusing avoids a special import path and accidental image padding.
        raise MediaError("Odd image dimensions are unsupported. Export an even-sized copy first.")
    if _rotation(stream) % 360:
        raise MediaError("Rotated video is unsupported. Bake rotation into a separate upright copy first.")
    if suffix is not None:
        allowed = _MOV_AUDIO if suffix == ".mov" else _MP4_AUDIO
        for audio in container.streams.audio:
            # Decoder implementations can have names such as mp3float while
            # representing the ordinary, safely remuxable MP3 codec family.
            codec = audio.codec_context.codec.canonical_name
            if codec not in allowed:
                raise MediaError(
                    f"Audio track {audio.index} uses {codec}, which cannot be safely copied to {suffix} "
                    "by this build. Choose MOV for supported PCM, or convert audio in a separate source copy."
                )
    return stream


def probe(path: str | Path) -> dict[str, Any]:
    """Inspect a local input without changing it; raise MediaError if unsupported."""
    try:
        source = Path(path).expanduser().resolve(strict=True)
    except OSError as exc:
        raise MediaError(f"The source file cannot be opened: {exc}") from exc
    if not source.is_file():
        raise MediaError("Choose a local video file.")
    try:
        with av.open(str(source), "r", options={"protocol_whitelist": "file"}) as container:
            video = _validate_streams(container)
            first = next(container.decode(video), None)
            if first is None:
                raise MediaError("No decodable video frames were found.")
            _validate_frame(video, first)
            duration = (float(video.duration * video.time_base)
                        if video.duration is not None else
                        float(container.duration / av.time_base) if container.duration is not None else None)
            rate = video.average_rate or video.guessed_rate
            return {
                "path": str(source), "name": source.name,
                "width": video.width, "height": video.height,
                "duration": duration, "fps": float(rate) if rate else None,
                "fps_rational": str(rate) if rate else None,
                "time_base": str(video.time_base), "frames": video.frames or None,
                "video_codec": video.codec_context.name,
                "pixel_format": first.format.name, "rotation": _rotation(video, first),
                "sample_aspect_ratio": str(video.sample_aspect_ratio or Fraction(1, 1)),
                "color": {key: int(getattr(video.codec_context, key)) for key in
                          ("color_range", "colorspace", "color_primaries", "color_trc")},
                "color_resolution": resolve_color(first, video.codec_context).receipt(),
                "audio": [{"index": s.index, "codec": s.codec_context.name,
                           "sample_rate": s.codec_context.sample_rate,
                           "layout": s.codec_context.layout.name,
                           "time_base": str(s.time_base)} for s in container.streams.audio],
                "container": container.format.name, "bytes": source.stat().st_size,
                "supported": True,
            }
    except MediaError:
        raise
    except (OSError, av.FFmpegError, StopIteration, ValueError) as exc:
        raise MediaError(f"Cannot import {source.name}: {exc}") from exc


class _Timeline:
    def __init__(self, presentation: bool = False) -> None:
        self.presentation = presentation
        self.digest = hashlib.sha256()
        self.count = 0
        self.first: Fraction | None = None
        self.last: Fraction | None = None
        self.end: Fraction | None = None

    def add(self, pts: int | None, time_base: Any, duration: int | None = None) -> Fraction:
        if pts is None or time_base is None:
            raise MediaError("A frame or audio packet has no timestamp; refusing to invent a timeline.")
        instant = pts * _fraction(time_base)
        if self.last is not None and instant <= self.last:
            raise MediaError("Non-increasing presentation timestamps are unsupported; repair a separate source copy.")
        duration_time = (duration or 0) * _fraction(time_base)
        # Video's visible intervals are defined by consecutive presentation
        # times and the final endpoint. A decoded B-frame can carry its packet's
        # decode-order duration, which need not equal the next PTS interval.
        timing = f"{instant.numerator}/{instant.denominator}"
        if not self.presentation:
            timing += f":{duration_time}"
        self.digest.update(f"{timing}\n".encode("ascii"))
        self.first = instant if self.first is None else self.first
        self.last = instant
        self.end = instant + duration_time
        self.count += 1
        return instant

    def receipt(self) -> dict[str, Any]:
        return {"count": self.count, "first": _rat(self.first), "last": _rat(self.last), "end": _rat(self.end),
                "sha256": self.digest.hexdigest()}


class _Audio:
    def __init__(self, stream: Any) -> None:
        self.codec = stream.codec_context.name
        self.sample_rate = stream.codec_context.sample_rate
        self.layout = stream.codec_context.layout.name
        self.disposition = int(stream.disposition.value)
        self.language = stream.metadata.get("language") or "und"
        # MOV/MP4 expose a track's user-facing name as handler_name; Matroska
        # exposes it as title. Normalize that equivalent before validation.
        self.label = stream.metadata.get("handler_name") or stream.metadata.get("title") or "SoundHandler"
        self.digest = hashlib.sha256()
        self.timeline = _Timeline()
        self.end: Fraction | None = None

    def add(self, packet: Any) -> None:
        instant = self.timeline.add(packet.pts, packet.time_base, packet.duration)
        payload = bytes(packet)
        self.digest.update(len(payload).to_bytes(8, "big"))
        self.digest.update(payload)
        self.end = instant + (packet.duration or 0) * _fraction(packet.time_base)

    def receipt(self) -> dict[str, Any]:
        return {"codec": self.codec, "sample_rate": self.sample_rate, "layout": self.layout,
                "disposition": self.disposition, "language": self.language, "label": self.label,
                "payload_sha256": self.digest.hexdigest(), "end": _rat(self.end),
                "timeline": self.timeline.receipt()}


def _validate_export(path: Path, video_expected: _Timeline,
                     audio_expected: list[_Audio], cancel: threading.Event | None,
                     dimensions: tuple[int, int], threads: int = 2,
                     sample_aspect_ratio: Fraction = Fraction(1, 1),
                     color_spec: ColorSpec | None = None) -> dict[str, Any]:
    timeline = _Timeline(presentation=True)
    with av.open(str(path), "r", options={"protocol_whitelist": "file"}) as output:
        video = output.streams.video[0]
        video.codec_context.thread_count = max(1, min(16, threads))
        if (video.width, video.height) != dimensions:
            raise MediaError("Export validation failed: output dimensions differ from the requested size.")
        observed_sar = _fraction(video.sample_aspect_ratio or Fraction(1, 1))
        if observed_sar != sample_aspect_ratio:
            raise MediaError("Export validation failed: the source pixel aspect ratio changed. No final file was saved.")
        observed_color = {key: int(getattr(video.codec_context, key)) for key in
                          ("color_range", "colorspace", "color_primaries", "color_trc")}
        if color_spec is not None and observed_color != color_spec.output_tags:
            raise MediaError("Export validation failed: SDR matrix/range/transfer/primaries tags differ from the resolved settings. No final file was saved.")
        if len(output.streams.audio) != len(audio_expected):
            raise MediaError("Export validation failed: an audio track is missing.")
        audio = {stream.index: _Audio(stream) for stream in output.streams.audio}
        for packet in output.demux():
            _check_cancel(cancel)
            if packet.stream.type == "video":
                for frame in packet.decode():
                    timeline.add(frame.pts, frame.time_base, frame.duration)
            elif packet.stream.type == "audio" and packet.size:
                audio[packet.stream.index].add(packet)
        observed_audio = [audio[s.index].receipt() for s in output.streams.audio]
    if timeline.receipt() != video_expected.receipt():
        raise MediaError("Export validation failed: presentation timing or frame count changed. No final file was saved.")
    expected_audio = [a.receipt() for a in audio_expected]
    if observed_audio != expected_audio:
        raise MediaError("Export validation failed: copied audio payload, timing, track layout, selection flags or labels changed. This container cannot preserve the source audio tracks exactly; no final file was saved.")
    return {"video_timeline": timeline.receipt(), "audio": observed_audio,
            "sample_aspect_ratio": str(observed_sar),
            "color_metadata": observed_color,
            "color_metadata_matches_resolved_settings": color_spec is not None,
            "timing_definition": "Exact rational presentation timestamps and final video endpoint; exact copied audio packet timing.",
            "decoded": True, "timing_preserved": True, "audio_bitstream_preserved": True}


def process_video(
    source: str | Path, destination: str | Path, settings: Settings, model: Any,
    cancel: threading.Event | None, progress: Callable[[dict[str, Any]], None] | None,
    preview_seconds: float | None = None,
) -> dict[str, Any]:
    """Export one local file, validate it, then commit without replacing any path.

    ``model.enhance(rgb, preset, scale, cancel=...)`` returns an uint8 RGB array.
    Progress receives dictionaries. Preview starts at the source's first frame,
    retains original timestamp offsets and copies whole intersecting audio
    packets; its audio endpoint can therefore exceed the requested cut slightly.
    """
    started = time.monotonic()
    try:
        source_path = Path(source).expanduser().resolve(strict=True)
    except OSError as exc:
        raise MediaError(f"The source file cannot be opened: {exc}") from exc
    requested = Path(destination).expanduser().absolute()
    if not source_path.is_file():
        raise MediaError("Choose a local video file.")
    if requested.exists() or requested.is_symlink():
        raise MediaError("The destination already exists. Choose a new output name; existing files are never replaced.")
    try:
        destination_path = requested.parent.resolve(strict=True) / requested.name
    except OSError as exc:
        raise MediaError(f"The output folder cannot be opened: {exc}. Choose an existing local folder.") from exc
    if destination_path == source_path:
        raise MediaError("The output cannot be the original file. Choose a new output name.")
    suffix = destination_path.suffix.lower()
    if suffix not in {".mp4", ".mov"}:
        raise MediaError("Choose an .mp4 or .mov output. These containers support this build's exact video timing checks.")
    if settings.scale not in {1, 2, 3, 4}:
        raise MediaError("Choose a scale of 1, 2, 3 or 4.")
    if settings.preset not in {"Preserve Detail", "Clean Compression"}:
        raise MediaError("Choose Preserve Detail or Clean Compression.")
    if preview_seconds is not None and (not math.isfinite(preview_seconds) or preview_seconds <= 0):
        raise MediaError("Preview duration must be a finite positive number of seconds.")
    _check_cancel(cancel)
    source_sha256 = _file_hash(source_path, cancel)
    temporary: Path | None = None
    try:
        # Audio priming can be muxed before the first video packet. Resolve
        # frame-level color before opening the output so its first header is
        # correct. A separate bounded first-frame read leaves the main input's
        # complete demux/audio timeline untouched.
        with av.open(str(source_path), "r", options={"protocol_whitelist": "file"}) as color_input:
            color_video = _validate_streams(color_input, suffix)
            color_video.codec_context.thread_count = max(1, min(16, settings.threads))
            first_frame = next(color_input.decode(color_video), None)
            if first_frame is None:
                raise MediaError("No decodable video frames were found.")
            _validate_frame(color_video, first_frame)
            color_spec = resolve_color(first_frame, color_video.codec_context)
        _check_cancel(cancel)
        with av.open(str(source_path), "r", options={"protocol_whitelist": "file"}) as input_container:
            input_video = _validate_streams(input_container, suffix)
            time_base = _fraction(input_video.time_base)
            input_video.codec_context.thread_count = max(1, min(16, settings.threads))
            expected_video = _Timeline(presentation=True)
            sample_aspect_ratio = _fraction(input_video.sample_aspect_ratio or Fraction(1, 1))
            expected_audio = [_Audio(s) for s in input_container.streams.audio]
            audio_by_index = {s.index: a for s, a in zip(input_container.streams.audio, expected_audio)}
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{destination_path.stem}.partial-", suffix=suffix, dir=destination_path.parent)
            os.close(descriptor)
            temporary = Path(temporary_name)
            dimensions = (input_video.width * settings.scale, input_video.height * settings.scale)
            with av.open(str(temporary), "w", format="mov" if suffix == ".mov" else "mp4",
                         options={"movflags": "+faststart", "avoid_negative_ts": "disabled"}) as output:
                output.metadata.update(input_container.metadata)
                rate = input_video.average_rate or input_video.guessed_rate or Fraction(30, 1)
                video = output.add_stream("libx264", rate=rate)
                video.width, video.height = dimensions
                video.pix_fmt = "yuv420p"
                video.time_base = time_base
                video.codec_context.time_base = time_base
                video.codec_context.sample_aspect_ratio = sample_aspect_ratio
                video.codec_context.thread_count = max(1, min(16, settings.threads))
                video.options = {"preset": "veryfast", "crf": "18", "bf": "0", "tune": "zerolatency"}
                video.metadata.update(input_video.metadata)
                apply_output_color(video.codec_context, color_spec)
                rgb_decoder, yuv_encoder = VideoReformatter(), VideoReformatter()
                audio_outputs = {}
                for stream in input_container.streams.audio:
                    copied = output.add_stream_from_template(stream)
                    copied.metadata.update(stream.metadata)
                    copied.disposition = int(stream.disposition.value)
                    if stream.metadata.get("title") and not stream.metadata.get("handler_name"):
                        copied.metadata["handler_name"] = stream.metadata["title"]
                    audio_outputs[stream.index] = copied
                cutoff: Fraction | None = None
                video_done = False
                audio_done: set[int] = set()
                packet_durations: dict[Fraction, Fraction] = {}

                def mux_video(encoded: Any) -> None:
                    # libx264 ignores AVFrame.duration and otherwise guesses the
                    # final frame's duration from average FPS. Preserve its real
                    # sample duration explicitly, including a VFR final frame.
                    instant = encoded.pts * _fraction(encoded.time_base)
                    duration = packet_durations.pop(instant)
                    units = duration / _fraction(encoded.time_base)
                    if units.denominator != 1:
                        raise MediaError("The encoder cannot represent this source frame duration exactly.")
                    encoded.duration = int(units)
                    output.mux(encoded)

                for packet in input_container.demux():
                    _check_cancel(cancel)
                    if packet.stream.type == "video":
                        if video_done:
                            continue
                        for frame in packet.decode():
                            _check_cancel(cancel)
                            _validate_frame(input_video, frame)
                            instant = frame.pts * _fraction(frame.time_base)
                            if cutoff is None and preview_seconds is not None:
                                cutoff = instant + Fraction(str(preview_seconds))
                            if cutoff is not None and instant >= cutoff:
                                video_done = True
                                continue
                            if frame.duration <= 0:
                                raise MediaError("A video frame has no reliable duration. Remux a separate MP4/MOV copy first.")
                            expected_video.add(frame.pts, frame.time_base, frame.duration)
                            frame_color = resolve_color(frame, input_video.codec_context)
                            if frame_color.signature != color_spec.signature:
                                raise MediaError("Changing color metadata within one video is unsupported. Export a separate, consistently tagged SDR copy first.")
                            rgb = frame_to_rgb(frame, spec=color_spec, reformatter=rgb_decoder)
                            enhanced = model.enhance(rgb, settings.preset, settings.scale, cancel=cancel)
                            _check_cancel(cancel)
                            if (not isinstance(enhanced, np.ndarray) or enhanced.dtype != np.uint8 or
                                    enhanced.shape != (dimensions[1], dimensions[0], 3)):
                                raise MediaError("The model returned an invalid RGB frame or incorrect output dimensions.")
                            result = rgb_to_yuv420(enhanced, color_spec, yuv_encoder)
                            result.pts = frame.pts
                            result.time_base = frame.time_base
                            result.duration = frame.duration
                            packet_durations[instant] = frame.duration * _fraction(frame.time_base)
                            for encoded in video.encode(result):
                                mux_video(encoded)
                            if progress:
                                duration = (float(input_video.duration * time_base)
                                            if input_video.duration is not None else None)
                                seconds = float(instant - (expected_video.first or 0))
                                target = preview_seconds or duration
                                progress({"phase": "processing", "frames": expected_video.count,
                                          "total_frames": input_video.frames or None,
                                          "seconds": seconds,
                                          "fraction": min(0.99, seconds / target) if target else None})
                    elif packet.stream.type == "audio" and packet.size:
                        if cutoff is not None and packet.pts is not None and packet.pts * packet.time_base >= cutoff:
                            audio_done.add(packet.stream.index)
                            if video_done and len(audio_done) == len(audio_outputs):
                                break
                            continue
                        audio_by_index[packet.stream.index].add(packet)
                        packet.stream = audio_outputs[packet.stream.index]
                        output.mux(packet)
                    # Continue demuxing a preview so all audio tracks reach the
                    # cut even if packets are not evenly interleaved.
                    if video_done and not audio_outputs:
                        break
                for encoded in video.encode(None):
                    _check_cancel(cancel)
                    mux_video(encoded)
            if not expected_video.count:
                raise MediaError("No video frames were exported.")
        if progress:
            progress({"phase": "verifying", "frames": expected_video.count,
                      "total_frames": expected_video.count, "fraction": 0.99, "seconds": None})
        validation = _validate_export(temporary, expected_video, expected_audio, cancel, dimensions,
                                      settings.threads, sample_aspect_ratio, color_spec)
        if _file_hash(source_path, cancel) != source_sha256:
            raise MediaError("The source changed while processing. No output was committed; retry after editing finishes.")
        output_sha256 = _file_hash(temporary, cancel)
        output_bytes = temporary.stat().st_size
        _check_cancel(cancel)
        # A hard link creates the final name atomically and fails if any file or
        # symlink has appeared there. The staged file is on the same filesystem.
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination_path)
        except FileExistsError as exc:
            raise MediaError("The destination appeared during processing. It was not replaced; choose a new name.") from exc
        except OSError as exc:
            raise MediaError(f"Cannot safely commit the output on this filesystem: {exc}. Choose a local APFS/ext4 output folder.") from exc
        receipt = {"source": str(source_path), "destination": str(destination_path),
                   "source_sha256": source_sha256, "output_sha256": output_sha256,
                   "output_bytes": output_bytes, "settings": asdict(settings),
                   "preview_seconds": preview_seconds, "elapsed_seconds": time.monotonic() - started,
                   "width": dimensions[0], "height": dimensions[1], "frames": expected_video.count,
                   "validation": validation, "original_unchanged": True,
                   "color": color_spec.receipt(),
                   "runtime": {"pyav": av.__version__,
                               "ffmpeg_libraries": {k: list(v) for k, v in av.library_versions.items()}}}
        if progress:
            progress({"phase": "complete", "frames": expected_video.count,
                      "total_frames": expected_video.count, "fraction": 1.0, "seconds": None})
        return receipt
    except (MediaError, FileNotFoundError):
        raise
    except (av.FFmpegError, OSError, ValueError) as exc:
        raise MediaError(f"Video processing failed: {exc}. The original has not been changed.") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

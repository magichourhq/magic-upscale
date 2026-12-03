"""Local desktop UI. All inference runs in one cancellable worker."""
from __future__ import annotations

import json
import copy
import hashlib
import math
import os
import stat
import sys
import time
import threading
import uuid
from pathlib import Path

# Qt otherwise inherits a caller's broader nested-protocol override. This app
# accepts self-contained local media only, including when started from a shell.
os.environ["QT_FFMPEG_PROTOCOL_WHITELIST"] = "file"

import av
import numpy as np
from PIL import Image
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QUrl, QStandardPaths
from PySide6.QtGui import QImage, QPixmap, QDesktopServices
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QLabel, QPushButton,
    QHBoxLayout, QVBoxLayout, QGridLayout, QFileDialog, QComboBox, QListWidget,
    QListWidgetItem, QProgressBar, QSlider, QSplitter, QDialog, QGraphicsView,
    QGraphicsScene, QMessageBox, QSpinBox, QSizePolicy)
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput

from .media import Settings, probe, process_video
from .color import frame_to_rgb
from .model import Model, pack_path


SOURCE_CHANGED = ("The source has changed or is no longer available. Existing exports are preserved. "
                  "Select Retry to verify and adopt the current file, or re-import it.")
SOURCE_UNKNOWN = ("This saved source has no verified identity. Existing exports are preserved. "
                  "Select Retry to verify the current file, or re-import it.")
RESULT_CHANGED = ("The saved result has changed or cannot be verified. Existing files are preserved. "
                  "Select Retry or generate a new preview before comparing it.")
_IDENTITY_KEYS = {"device", "inode", "bytes", "mtime_ns", "ctime_ns"}
_PLAYLIST_FORMATS = {"hls", "dash", "concat", "concatf"}
_PLAYLIST_ERROR = "Playlists and streaming manifests are unsupported. Import a self-contained local video file."


class SourceChangedError(ValueError):
    pass


class ResultChangedError(ValueError):
    pass


def _identity(stat_result):
    if not stat.S_ISREG(stat_result.st_mode):
        raise SourceChangedError(SOURCE_CHANGED)
    return {"device": stat_result.st_dev, "inode": stat_result.st_ino,
            "bytes": stat_result.st_size, "mtime_ns": stat_result.st_mtime_ns,
            "ctime_ns": stat_result.st_ctime_ns}


def source_identity(path):
    """A cheap cache-invalidation fingerprint, not a content checksum."""
    try:
        return _identity(Path(path).stat())
    except OSError as exc:
        raise SourceChangedError(SOURCE_CHANGED) from exc


def _valid_identity(value):
    return (isinstance(value, dict) and set(value) == _IDENTITY_KEYS
            and all(type(v) is int for v in value.values())
            and all(value[key] >= 0 for key in ("device", "inode", "bytes")))


def _valid_hash(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _rejected_import(job):
    return (job["status"] == "failed" and not _valid_identity(job.get("source_identity"))
            and not job.get("source_changed") and not job.get("preview") and not job.get("output"))


def _check_source(job):
    expected = job.get("source_identity")
    if not _valid_identity(expected):
        raise SourceChangedError(SOURCE_UNKNOWN)
    if job.get("source_changed") or source_identity(job["source"]) != expected:
        raise SourceChangedError(SOURCE_CHANGED)
    return expected


def checked_source_hash(job, cancel, require_hash=False):
    """Read in a worker, checking both the opened inode and its current path."""
    expected = _check_source(job)
    wanted = job.get("source_sha256")
    if require_hash and not _valid_hash(wanted):
        raise SourceChangedError(SOURCE_UNKNOWN)
    digest = hashlib.sha256()
    try:
        with Path(job["source"]).open("rb") as handle:
            if _identity(os.fstat(handle.fileno())) != expected:
                raise SourceChangedError(SOURCE_CHANGED)
            while True:
                if cancel.is_set():
                    raise InterruptedError("Cancelled while checking the source file.")
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            if _identity(os.fstat(handle.fileno())) != expected:
                raise SourceChangedError(SOURCE_CHANGED)
        _check_source(job)
    except InterruptedError:
        raise
    except OSError as exc:
        raise SourceChangedError(SOURCE_CHANGED) from exc
    actual = digest.hexdigest()
    if _valid_hash(wanted) and actual != wanted:
        raise SourceChangedError(SOURCE_CHANGED)
    return actual


def _result_identity(path):
    try:
        return source_identity(path)
    except SourceChangedError as exc:
        raise ResultChangedError(RESULT_CHANGED) from exc


def _valid_result_meta(meta):
    return (isinstance(meta, dict) and _valid_hash(meta.get("source_sha256"))
            and _valid_hash(meta.get("sha256")) and _valid_identity(meta.get("identity"))
            and _valid_hash(meta.get("receipt_sha256")) and _valid_identity(meta.get("receipt_identity")))


def _hash_result(path, identity, cancel):
    digest = hashlib.sha256()
    try:
        if _result_identity(path) != identity:
            raise ResultChangedError(RESULT_CHANGED)
        with Path(path).open("rb") as handle:
            if _identity(os.fstat(handle.fileno())) != identity:
                raise ResultChangedError(RESULT_CHANGED)
            while True:
                if cancel.is_set():
                    raise InterruptedError("Cancelled while checking the saved result.")
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            if _identity(os.fstat(handle.fileno())) != identity:
                raise ResultChangedError(RESULT_CHANGED)
        if _result_identity(path) != identity:
            raise ResultChangedError(RESULT_CHANGED)
    except InterruptedError:
        raise
    except (OSError, SourceChangedError) as exc:
        raise ResultChangedError(RESULT_CHANGED) from exc
    return digest.hexdigest()


def artifact_metadata(path, receipt, cancel):
    """Called off the UI thread after the exact completed receipt is saved."""
    sidecar = Path(str(path) + ".receipt.json")
    identity = _result_identity(path)
    if _hash_result(path, identity, cancel) != receipt["output_sha256"]:
        raise ResultChangedError(RESULT_CHANGED)
    receipt_identity = _result_identity(sidecar)
    return {"source_sha256": receipt["source_sha256"], "sha256": receipt["output_sha256"],
            "identity": identity, "receipt_identity": receipt_identity,
            "receipt_sha256": _hash_result(sidecar, receipt_identity, cancel)}


def comparison_key(job, kind):
    source = _check_source(job)
    meta = job.get(kind + "_meta")
    if (not _valid_result_meta(meta) or not _valid_hash(job.get("source_sha256"))
            or meta["source_sha256"] != job["source_sha256"]):
        raise ResultChangedError(RESULT_CHANGED)
    path = job[kind]
    if (_result_identity(path) != meta["identity"]
            or _result_identity(str(path) + ".receipt.json") != meta["receipt_identity"]):
        raise ResultChangedError(RESULT_CHANGED)
    # File identities cheaply invalidate a previously hashed association. This
    # cache never treats a stat fingerprint as a new content verification.
    identity = (job["source"], source, job["source_sha256"], path,
                meta["identity"], meta["sha256"], meta["receipt_identity"], meta["receipt_sha256"])
    # Signals carry QVariant dictionaries; a plain digest avoids tuple/list
    # coercion changing an otherwise identical key across thread boundaries.
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_comparison(job, kind, cancel):
    before = comparison_key(job, kind)
    checked_source_hash(job, cancel, require_hash=True)
    path, meta = job[kind], job[kind + "_meta"]
    if _hash_result(path, meta["identity"], cancel) != meta["sha256"]:
        raise ResultChangedError(RESULT_CHANGED)
    sidecar = Path(str(path) + ".receipt.json")
    if (meta["receipt_identity"]["bytes"] > 1024 * 1024
            or _hash_result(sidecar, meta["receipt_identity"], cancel) != meta["receipt_sha256"]):
        raise ResultChangedError(RESULT_CHANGED)
    try:
        with sidecar.open("rb") as handle:
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ResultChangedError(RESULT_CHANGED)
        receipt = json.loads(raw)
        valid = (receipt.get("source_sha256") == job["source_sha256"]
                 and receipt.get("output_sha256") == meta["sha256"]
                 and Path(receipt["source"]).resolve() == Path(job["source"]).resolve()
                 and Path(receipt["destination"]).resolve() == Path(path).resolve()
                 and (receipt.get("preview_seconds") is None) == (kind == "output")
                 and all(receipt.get("validation", {}).get(key) is True for key in
                         ("decoded", "timing_preserved", "audio_bitstream_preserved")))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ResultChangedError(RESULT_CHANGED) from exc
    if not valid or comparison_key(job, kind) != before:
        raise ResultChangedError(RESULT_CHANGED)
    return before


def reject_manifest(path):
    # Reject common manifests before a demuxer can follow even local nested
    # references. The format check below also covers less common disguises.
    path = Path(path)
    if path.suffix.lower() in {".m3u", ".m3u8", ".mpd", ".ffconcat"}:
        raise ValueError(_PLAYLIST_ERROR)
    with path.open("rb") as handle:
        header = handle.read(4096).lstrip(b"\xef\xbb\xbf \r\n\t")
    if (header.startswith((b"#EXTM3U", b"ffconcat version"))
            or (header.startswith(b"<") and b"<MPD" in header)):
        raise ValueError(_PLAYLIST_ERROR)


def inspect_source(path):
    before = source_identity(path)
    reject_manifest(path)
    info = probe(path)
    if set(info["container"].split(",")) & _PLAYLIST_FORMATS:
        raise ValueError(_PLAYLIST_ERROR)
    if source_identity(path) != before:
        raise SourceChangedError(SOURCE_CHANGED)
    return info, before


class SourceVerifier(QThread):
    verified = Signal(dict)

    def __init__(self, request, parent=None):
        super().__init__(parent)
        self.request = copy.deepcopy(request)
        self.cancel_event = threading.Event()

    def run(self):
        result = {"token": self.request["token"], "job_id": self.request["job"]["id"],
                  "artifact": self.request["artifact"], "kind": self.request["kind"]}
        try:
            result["key"] = verify_comparison(self.request["job"], self.request["kind"], self.cancel_event)
            result["ok"] = True
        except InterruptedError:
            result["cancelled"] = True
        except Exception as exc:
            result.update(ok=False, error=str(exc), source_changed=isinstance(exc, SourceChangedError))
        self.verified.emit(result)


def pixmap(rgb):
    a = np.ascontiguousarray(rgb)
    return QPixmap.fromImage(QImage(a.data, a.shape[1], a.shape[0], a.strides[0], QImage.Format.Format_RGB888).copy())


class FrameReader:
    """Decode at a requested presentation time, retaining just two frames."""
    def __init__(self, path):
        reject_manifest(path)
        self.container = av.open(str(path), options={"protocol_whitelist": "file"})
        if set(self.container.format.name.split(",")) & _PLAYLIST_FORMATS:
            self.container.close()
            raise ValueError(_PLAYLIST_ERROR)
        self.stream = self.container.streams.video[0]
        self.stream.thread_type = "SLICE"
        self.stream.codec_context.thread_count = 1
        self.sample_aspect_ratio = float(self.stream.sample_aspect_ratio or 1)
        self.rgb_reformatter = av.video.reformatter.VideoReformatter()
        # QMediaPlayer positions use the container clock, including any audio
        # that precedes the video. Rebasing video to its own first PTS makes
        # delayed-video inputs display future motion against the audio.
        self.start = float(self.container.start_time or 0) / av.time_base
        if self.stream.duration is not None:
            endpoint = float(((self.stream.start_time or 0) + self.stream.duration) * self.stream.time_base)
            self.duration = max(0., endpoint - self.start)
        else:
            self.duration = float(self.container.duration or 0) / av.time_base
        # Keep the final video frame visible while any longer audio tail plays.
        self.duration = max(self.duration, float(self.container.duration or 0) / av.time_base)
        self.iterator = iter(self.container.decode(self.stream))
        self.current = self.next = None
        self.last_time = -1.0

    def frame_at(self, seconds):
        target = max(0.0, seconds) + self.start
        if seconds < self.last_time - .001 or seconds > self.last_time + 1.0:
            self.container.seek(int(target / self.stream.time_base), stream=self.stream, backward=True)
            self.iterator = iter(self.container.decode(self.stream))
            self.current = self.next = None
        self.last_time = seconds
        if self.next is None:
            self.next = next(self.iterator, None)
        while self.next is not None and float(self.next.pts * self.next.time_base) <= target + 0.00001:
            self.current = self.next
            self.next = next(self.iterator, None)
        frame = self.current
        return frame_to_rgb(frame, self.stream.codec_context, reformatter=self.rgb_reformatter) if frame is not None else None

    def close(self):
        self.container.close()

    def next_frame_time(self):
        if self.next is None:
            return None
        return float(self.next.pts * self.next.time_base) - self.start


class ImagePanel(QLabel):
    clicked = Signal(float, float)

    def __init__(self, empty):
        super().__init__(empty)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(200, 180)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setStyleSheet("background:#0d1018;border:1px solid #292c3c;border-radius:10px;color:#9196ad;")
        self.rgb = None
        self.sample_aspect_ratio = 1.

    def set_frame(self, rgb, sample_aspect_ratio=1.):
        self.rgb = rgb
        self.sample_aspect_ratio = float(sample_aspect_ratio)
        self._draw()

    def clear_frame(self, text="Video has not started"):
        self.rgb = None
        self.clear()
        self.setText(text)

    def _draw(self):
        if self.rgb is not None:
            width, height = self._display_size()
            self.setPixmap(pixmap(self.rgb).scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _display_size(self):
        height, width = self.rgb.shape[:2]
        display_width = width * self.sample_aspect_ratio
        factor = min(self.width() / display_width, self.height() / height)
        return max(1, round(display_width * factor)), max(1, round(height * factor))

    def resizeEvent(self, event):
        self._draw()
        super().resizeEvent(event)

    def mousePressEvent(self, event):
        if self.rgb is not None:
            h, w = self.rgb.shape[:2]
            displayed_width, displayed_height = self._display_size()
            x = (event.position().x() - (self.width() - displayed_width) / 2) * w / displayed_width
            y = (event.position().y() - (self.height() - displayed_height) / 2) * h / displayed_height
            self.clicked.emit(max(0., min(1., x / w)), max(0., min(1., y / h)))


class Comparison(QWidget):
    def __init__(self):
        super().__init__()
        self.original = self.result = None
        self.original_path = None
        self.position = 0.0
        self.limit = 0.0
        self.playing = False
        self.anchor = 0.0
        self.crop_center = (.5, .5)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(.7)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.left = ImagePanel("Import a video to begin")
        self.right = ImagePanel("Generate a preview to compare")
        self.left.clicked.connect(self.set_crop)
        self.right.clicked.connect(self.set_crop)
        self.play_button = QPushButton("▶  Play")
        self.play_button.clicked.connect(self.toggle)
        self.step_button = QPushButton("Next frame")
        self.step_button.clicked.connect(self.step)
        self.crop_button = QPushButton("Inspect pixels")
        self.crop_button.clicked.connect(self.crop_dialog)
        self.crop_button.setToolTip("Click either image to choose a region. Inspect matching source pixels and native output pixels.")
        self.mute = QPushButton("Audio on")
        self.mute.setCheckable(True)
        self.mute.toggled.connect(lambda x: (self.audio.setMuted(x), self.mute.setText("Muted" if x else "Audio on")))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.sliderMoved.connect(lambda x: self.seek(x / 1000))
        self.time_label = QLabel("00:00 / 00:00")
        labels = QHBoxLayout()
        self.source_label = QLabel("ORIGINAL")
        self.output_label = QLabel("RESTORED PREVIEW")
        labels.addWidget(self.source_label)
        labels.addWidget(self.output_label)
        panels = QHBoxLayout()
        panels.addWidget(self.left, 1)
        panels.addWidget(self.right, 1)
        controls = QHBoxLayout()
        for w in (self.play_button, self.step_button, self.crop_button, self.mute):
            controls.addWidget(w)
        controls.addStretch()
        controls.addWidget(self.time_label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(labels)
        layout.addLayout(panels, 1)
        layout.addWidget(self.slider)
        layout.addLayout(controls)
        note = QLabel("One presentation clock · Click an image to choose a pixel crop")
        note.setObjectName("muted")
        layout.addWidget(note)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self.tick)

    def set_crop(self, x, y):
        self.crop_center = (x, y)

    def load(self, original, result=None):
        self.pause()
        for reader in (self.original, self.result):
            if reader is not None:
                reader.close()
        self.original = self.result = None
        self.left.clear_frame("Loading original…")
        self.right.clear_frame("Generate a preview to compare")
        self.output_label.setText("RESTORED PREVIEW")
        self.original_path = Path(original)
        self.original = FrameReader(original)
        self.result = FrameReader(result) if result else None
        self.limit = min(self.original.duration, self.result.duration) if self.result else self.original.duration
        self.slider.setRange(0, max(1, int(self.limit * 1000)))
        self.player.setSource(QUrl.fromLocalFile(str(original)))
        if not result:
            self.right.rgb = None
            self.right.clear()
            self.right.setText("Generate a preview to compare")
        self.seek(0)

    def seek(self, seconds):
        self.position = max(0, min(seconds, self.limit))
        self.player.setPosition(round(self.position * 1000))
        self.render()

    def render(self):
        if self.original is None:
            return
        try:
            a = self.original.frame_at(self.position)
            b = self.result.frame_at(self.position) if self.result else None
            if a is not None:
                self.left.set_frame(a, getattr(self.original, "sample_aspect_ratio", 1))
            else:
                self.left.clear_frame()
            if b is not None:
                self.right.set_frame(b, getattr(self.result, "sample_aspect_ratio", 1))
            elif self.result is not None:
                self.right.clear_frame()
            self.slider.setValue(int(self.position * 1000))
            self.time_label.setText(f"{self.position:.2f}s / {self.limit:.2f}s")
        except Exception as exc:
            self.pause()
            self.output_label.setText(f"Playback error: {exc}")

    def toggle(self):
        if self.playing:
            self.pause()
        elif self.original:
            if self.position >= self.limit - .05:
                self.seek(0)
            self.anchor = time.monotonic() - self.position
            self.playing = True
            self.player.play()
            self.timer.start()
            self.play_button.setText("Ⅱ  Pause")

    def pause(self):
        self.playing = False
        self.timer.stop()
        self.player.pause()
        self.play_button.setText("▶  Play")

    def tick(self):
        # Both frame readers are sampled from this same monotonic clock.
        self.position = min(time.monotonic() - self.anchor, self.limit)
        self.render()
        if abs(self.player.position() / 1000 - self.position) > .08:
            self.player.setPosition(round(self.position * 1000))
        if self.position >= self.limit:
            self.pause()

    def step(self):
        self.pause()
        if self.original:
            instant = self.original.next_frame_time()
            if instant is not None:
                self.seek(instant)

    def crop_dialog(self):
        self.pause()
        if self.left.rgb is None or self.right.rgb is None:
            QMessageBox.information(self, "Pixel inspection", "Generate a preview first, then click an image to choose a region.")
            return
        a, b = self.left.rgb, self.right.rgb
        h, w = a.shape[:2]
        factor = b.shape[1] / w
        x = min(max(0, int(self.crop_center[0] * w) - 32), max(0, w - 64))
        y = min(max(0, int(self.crop_center[1] * h) - 32), max(0, h - 64))
        ah, aw = min(64, h - y), min(64, w - x)
        source = np.asarray(Image.fromarray(a[y:y + ah, x:x + aw]).resize((round(aw * factor), round(ah * factor)), Image.Resampling.NEAREST))
        output = b[round(y * factor):round((y + ah) * factor), round(x * factor):round((x + aw) * factor)]
        dialog = QDialog(self)
        dialog.setWindowTitle("Pixel inspection • native output pixels")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"Source region x={x}, y={y}, {aw}×{ah}. Original enlarged {factor:g}× with nearest-neighbor; output shown at 100%."))
        row = QHBoxLayout()
        for name, rgb in (("Original", source), ("Restored", output)):
            col = QVBoxLayout()
            col.addWidget(QLabel(name))
            scene = QGraphicsScene(dialog)
            scene.addPixmap(pixmap(rgb))
            view = QGraphicsView(scene)
            view.setMinimumSize(290, 290)
            col.addWidget(view)
            row.addLayout(col)
        layout.addLayout(row)
        dialog.resize(760, 410)
        dialog.exec()

    def close_readers(self):
        self.pause()
        self.player.setSource(QUrl())
        for r in (self.original, self.result):
            if r:
                r.close()
        self.original = self.result = None


class Worker(QThread):
    progress = Signal(dict)
    finished_job = Signal(dict)

    def __init__(self, job, destination, preview=False):
        super().__init__()
        self.job = copy.deepcopy(job)
        self.destination = destination
        self.preview = preview
        self.cancel_event = threading.Event()

    def run(self):
        started = time.monotonic()
        committed = False
        try:
            settings = Settings(scale=self.job["scale"], preset=self.job["preset"], provider=self.job["provider"], threads=2)
            self.progress.emit({"phase": "Checking source identity", "fraction": 0})
            source_sha256 = checked_source_hash(self.job, self.cancel_event)
            self.progress.emit({"phase": "Verifying offline model pack", "fraction": 0})
            model = Model(pack_path(self.job["model"], self.job["scale"]), self.job["provider"], 2)
            _check_source(self.job)
            receipt = process_video(Path(self.job["source"]), self.destination, settings, model,
                self.cancel_event, self.progress.emit, 2.0 if self.preview else None)
            committed = True
            receipt["model"] = model.receipt()
            with Path(str(self.destination) + ".receipt.json").open("x") as f:
                json.dump(receipt, f, indent=2)
            if receipt["source_sha256"] != source_sha256:
                raise SourceChangedError(SOURCE_CHANGED)
            _check_source(self.job)
            metadata = artifact_metadata(self.destination, receipt, self.cancel_event)
            _check_source(self.job)
            self.finished_job.emit({"status": "complete", "path": str(self.destination),
                                   "source_sha256": source_sha256, "source_identity": self.job["source_identity"],
                                   "artifact_meta": metadata,
                                   "seconds": time.monotonic() - started})
        except Exception as exc:
            result = {"status": "cancelled" if self.cancel_event.is_set() else "failed", "error": str(exc)}
            if isinstance(exc, (SourceChangedError, ResultChangedError)):
                result.update(status="failed", source_changed=isinstance(exc, SourceChangedError))
            if committed and self.destination.is_file():
                result["preserved_artifact"] = str(self.destination)
                result["error"] += (f" Saved file preserved but not marked complete: {self.destination}. "
                                    "Final verification did not finish. Retry uses a new filename.")
            self.finished_job.emit(result)


STYLE = """
QWidget { background:#141722; color:#f0f0f6; font-family:Inter, 'DejaVu Sans', sans-serif; font-size:13px; }
QMainWindow { background:#141722; }
QLabel#brand {font-size:25px;font-weight:700;letter-spacing:-1px;}
QLabel#muted {color:#979bb0;}
QLabel#badge {background:#24372e;color:#a7ebc5;border:1px solid #355843;border-radius:12px;padding:5px 12px;font-weight:600;}
QLabel#section {font-weight:700;font-size:14px;}
QPushButton {background:#242838;border:1px solid #383d51;border-radius:7px;padding:9px 13px;}
QPushButton:hover {background:#32374c;border-color:#7b6beb;}
QPushButton:disabled {color:#666b80;background:#1d202c;}
QPushButton#primary {background:#8063ee;border:1px solid #9e88ff;color:white;font-weight:700;}
QPushButton#primary:disabled {background:#1d202c;border-color:#303447;color:#666b80;}
QComboBox,QSpinBox {background:#212534;border:1px solid #383d51;border-radius:6px;padding:8px;}
QComboBox QAbstractItemView {background:#212534;selection-background-color:#55428f;}
QListWidget {background:#191d2a;border:1px solid #2b3042;border-radius:8px;outline:none;}
QListWidget::item {padding:12px 8px;border-bottom:1px solid #2a2e3e;}
QListWidget::item:selected {background:#393052;color:white;}
QProgressBar {background:#242838;border:0;border-radius:4px;text-align:center;height:15px;}
QProgressBar::chunk {background:#8e75f2;border-radius:4px;}
QSlider::groove:horizontal {height:4px;background:#363b4f;border-radius:2px;}
QSlider::handle:horizontal {width:13px;background:#b7a5ff;margin:-5px 0;border-radius:6px;}
QSplitter::handle {background:#292d3e;width:1px;}
"""


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Magic Upscale by Magic Hour")
        self.resize(1280, 820)
        self.setMinimumSize(1020, 680)
        self.setAcceptDrops(True)
        self.jobs = []
        self.worker = None
        self.active_id = None
        self.batch_running = False
        self.preview_running = False
        self.output_directory = None
        self.source_verifier = None
        self._pending_source_verification = None
        self._source_verification_token = 0
        self._closing = False
        self._verified_comparisons = {}
        self._displayed_artifact = None
        self.data = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
        self.data.mkdir(parents=True, exist_ok=True)
        self.cache = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)) / "previews"
        self.cache.mkdir(parents=True, exist_ok=True)
        outer = QWidget()
        self.setCentralWidget(outer)
        layout = QVBoxLayout(outer)
        layout.setContentsMargins(26, 20, 26, 18)
        header = QHBoxLayout()
        brand = QLabel("✦  Magic Upscale")
        brand.setObjectName("brand")
        header.addWidget(brand)
        by = QLabel("by Magic Hour")
        by.setObjectName("muted")
        header.addWidget(by)
        header.addStretch()
        badge = QLabel("●  Offline · Local processing")
        badge.setObjectName("badge")
        header.addWidget(badge)
        layout.addLayout(header)
        subtitle = QLabel("Restore the detail. Keep the original.")
        subtitle.setObjectName("muted")
        layout.addWidget(subtitle)
        layout.addSpacing(14)
        split = QSplitter()
        left = QWidget()
        sidebar = QVBoxLayout(left)
        sidebar.setContentsMargins(0, 0, 18, 0)
        bar = QHBoxLayout()
        label = QLabel("BATCH QUEUE")
        label.setObjectName("section")
        bar.addWidget(label)
        bar.addStretch()
        self.count = QLabel("0 files")
        self.count.setObjectName("muted")
        bar.addWidget(self.count)
        sidebar.addLayout(bar)
        self.add_button = QPushButton("＋  Import videos")
        self.add_button.clicked.connect(self.choose_files)
        sidebar.addWidget(self.add_button)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self.select_job)
        sidebar.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.cancel_button = QPushButton("Cancel file")
        self.cancel_button.clicked.connect(self.cancel_selected)
        self.retry_button = QPushButton("Retry")
        self.retry_button.clicked.connect(self.retry_selected)
        row.addWidget(self.cancel_button)
        row.addWidget(self.retry_button)
        sidebar.addLayout(row)
        remove = QPushButton("Remove finished files")
        remove.clicked.connect(self.remove_finished)
        sidebar.addWidget(remove)
        right = QWidget()
        content = QVBoxLayout(right)
        content.setContentsMargins(18, 0, 0, 0)
        self.file_title = QLabel("Your video, restored locally")
        self.file_title.setObjectName("section")
        self.file_info = QLabel("Drop files here or import a batch. No account required.")
        self.file_info.setObjectName("muted")
        self.file_info.setWordWrap(True)
        content.addWidget(self.file_title)
        content.addWidget(self.file_info)
        self.compare = Comparison()
        content.addWidget(self.compare, 1)
        settings = QGridLayout()
        self.preset = QComboBox()
        self.preset.addItems(["Preserve Detail", "Clean Compression"])
        self.scale = QComboBox()
        self.scale.addItems(["2× upscale", "4× upscale"])
        self.model = QComboBox()
        self.model.addItems(["Nomos SPAN", "Real-ESRGAN General"])
        self.provider = QComboBox()
        self.provider.addItems(["CPU", "Core ML (Mac)"])
        for i, (name, w) in enumerate((("Preset", self.preset), ("Output", self.scale), ("Model", self.model), ("Compute", self.provider))):
            label = QLabel(name)
            label.setObjectName("muted")
            settings.addWidget(label, 0, i)
            settings.addWidget(w, 1, i)
        content.addLayout(settings)
        self.preset_note = QLabel("Preserve Detail: learned spatial restoration. Check faces and small text in the preview.")
        self.preset_note.setObjectName("muted")
        self.preset_note.setWordWrap(True)
        self.preset.currentTextChanged.connect(self.update_preset_note)
        for control in (self.preset, self.scale, self.model, self.provider):
            control.currentIndexChanged.connect(self.settings_changed)
        content.addWidget(self.preset_note)
        buttons = QHBoxLayout()
        self.preview_button = QPushButton("Generate 2s preview")
        self.preview_button.clicked.connect(self.make_preview)
        self.folder_button = QPushButton("Output folder…")
        self.folder_button.clicked.connect(self.choose_folder)
        self.start_button = QPushButton("Upscale batch")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.start_batch)
        buttons.addWidget(self.preview_button)
        buttons.addWidget(self.folder_button)
        buttons.addStretch()
        buttons.addWidget(self.start_button)
        content.addLayout(buttons)
        self.destination_label = QLabel("Exports: Magic Upscale folder beside each original. New filenames every time.")
        self.destination_label.setObjectName("muted")
        self.destination_label.setWordWrap(True)
        content.addWidget(self.destination_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        content.addWidget(self.progress)
        self.status = QLabel("Ready. Your videos stay on this device.")
        self.status.setWordWrap(True)
        content.addWidget(self.status)
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([285, 920])
        layout.addWidget(split, 1)
        footer = QLabel("Free and open source · No account · No telemetry · Originals are never overwritten")
        footer.setObjectName("muted")
        layout.addWidget(footer)
        self.restore_queue()
        self.source_watch = QTimer(self)
        self.source_watch.setInterval(500)
        self.source_watch.timeout.connect(self.watch_selected_source)
        self.source_watch.start()

    def choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Import videos", "", "Videos (*.mp4 *.mov *.mkv *.webm *.avi *.m4v);;All files (*)")
        self.import_files(files)

    def import_files(self, files):
        first_new = len(self.jobs)
        for file in files:
            path = Path(file).expanduser().resolve()
            if not path.is_file():
                continue
            try:
                info, identity = inspect_source(path)
                self.jobs.append({"id": uuid.uuid4().hex, "source": str(path), "name": path.name,
                                  "info": info, "source_identity": identity, "status": "ready", "error": "", **self.current_settings()})
            except Exception as exc:
                self.jobs.append({"id": uuid.uuid4().hex, "source": str(path), "name": path.name, "info": {}, "status": "failed", "error": str(exc)})
        self.refresh()
        if len(self.jobs) > first_new:
            self.list.setCurrentRow(first_new)

    def selected(self):
        row = self.list.currentRow()
        return self.jobs[row] if 0 <= row < len(self.jobs) else None

    def refresh(self):
        selected = self.list.currentRow()
        self.list.blockSignals(True)
        self.list.clear()
        for job in self.jobs:
            text = f"{job['name']}\n{job['status'].capitalize()}"
            if "scale" in job:
                text += f" · {job['scale']}× · {job['preset']}"
            item = QListWidgetItem(text)
            item.setToolTip(job.get("error") or job.get("output") or job["source"])
            self.list.addItem(item)
        self.list.setCurrentRow(min(selected, len(self.jobs) - 1))
        self.list.blockSignals(False)
        self.count.setText(f"{len(self.jobs)} files")
        self.save_queue()

    def select_job(self, row):
        self.cancel_source_verification()
        self._displayed_artifact = None
        job = self.selected()
        if not job:
            return
        self.file_title.setText(job["name"])
        info = job.get("info", {})
        duration_label = f"{info['duration']:.2f}s" if info.get("duration") is not None else "duration unknown"
        self.file_info.setText(f"{info.get('width','?')} × {info.get('height','?')} · {duration_label} · {info.get('video_codec','unknown')} · {len(info.get('audio',[]))} audio track(s)")
        for control in (self.preset, self.scale, self.model, self.provider):
            control.blockSignals(True)
        self.preset.setCurrentText(job.get("preset", "Preserve Detail"))
        self.scale.setCurrentIndex(0 if job.get("scale", 2) == 2 else 1)
        self.model.setCurrentIndex(0 if job.get("model", "nomos") == "nomos" else 1)
        self.provider.setCurrentIndex(0 if job.get("provider", "cpu") == "cpu" else 1)
        for control in (self.preset, self.scale, self.model, self.provider):
            control.blockSignals(False)
        self.update_preset_note()
        if _rejected_import(job):
            self.clear_comparison("Source could not be imported")
            self.status.setText(job.get("error") or SOURCE_UNKNOWN)
            return
        if not self.guard_source(job):
            return
        try:
            kind = "output" if job["status"] == "complete" else "preview"
            result = job.get(kind)
            if result and not Path(result).is_file():
                if kind == "preview":
                    job.pop("preview", None)
                    job.pop("preview_meta", None)
                    result = None
                else:
                    self.invalidate_result(job)
                    return
            self.compare.load(job["source"])
            if result:
                key = comparison_key(job, kind)
                if key in self._verified_comparisons:
                    self.load_verified_comparison(job, kind, key)
                else:
                    self.status.setText("Checking source and saved result before comparison…")
                    self._pending_source_verification = {"token": self._source_verification_token,
                        "job": copy.deepcopy(job), "kind": kind, "artifact": result}
                    self.start_source_verification()
            else:
                self.show_job_guidance(job)
        except SourceChangedError as exc:
            self.invalidate_source(job, str(exc))
        except ResultChangedError:
            self.invalidate_result(job)
        except Exception as exc:
            self.status.setText(str(exc))

    def show_job_guidance(self, job):
        guidance = {
            "complete": "Complete. Review the verified export or change settings to start a new attempt.",
            "ready": "Ready. Generate a preview or export this file.",
            "queued": "Queued. Waiting for the active export.",
            "processing": "Processing. Cancel remains available.",
            "previewing": "Generating preview. Cancel remains available.",
            "cancelled": "Cancelled. Select Retry to prepare a new attempt.",
            "interrupted": "Interrupted. Select Retry to prepare a new attempt.",
            "failed": "Failed. Select Retry to prepare a new attempt.",
        }
        self.status.setText(job.get("error") or guidance[job["status"]])

    def clear_comparison(self, source_text="Source changed. Select Retry to reload."):
        self._displayed_artifact = None
        self.compare.close_readers()
        self.compare.left.clear_frame(source_text)
        self.compare.right.clear_frame("Existing result files are preserved")
        self.compare.position = self.compare.limit = 0.
        self.compare.slider.setRange(0, 0)
        self.compare.time_label.setText("0.00s / 0.00s")

    def invalidate_source(self, job, message=SOURCE_CHANGED):
        job.update(status="failed", source_changed=True, error=message)
        job.pop("preview", None)
        job.pop("preview_meta", None)
        if job["id"] == self.active_id and self.worker:
            self.worker.cancel_event.set()
        if self.selected() and self.selected()["id"] == job["id"]:
            self.cancel_source_verification()
            self.clear_comparison()
            self.file_info.setText("Source needs verification · Select Retry or re-import")
            self.status.setText(message)
        self.refresh()

    def invalidate_result(self, job):
        job.update(status="failed", error=RESULT_CHANGED)
        job.pop("preview", None)
        job.pop("preview_meta", None)
        if self.selected() and self.selected()["id"] == job["id"]:
            self.cancel_source_verification()
            self.clear_comparison("Saved result needs verification")
            if self.guard_source(job):
                try:
                    self.compare.load(job["source"])
                except Exception:
                    pass
            self.status.setText(RESULT_CHANGED)
        self.refresh()

    def guard_source(self, job):
        try:
            _check_source(job)
            return True
        except SourceChangedError as exc:
            self.invalidate_source(job, str(exc))
            return False

    def cancel_source_verification(self):
        self._source_verification_token += 1
        self._pending_source_verification = None
        if self.source_verifier:
            self.source_verifier.cancel_event.set()

    def start_source_verification(self):
        if self._closing or self.source_verifier or not self._pending_source_verification:
            return
        request, self._pending_source_verification = self._pending_source_verification, None
        self.source_verifier = SourceVerifier(request, self)
        self.source_verifier.verified.connect(self.source_verification_done)
        self.source_verifier.finished.connect(self.source_verifier_stopped)
        self.source_verifier.start()

    def source_verifier_stopped(self):
        if self.source_verifier:
            self.source_verifier.deleteLater()
        self.source_verifier = None
        self.start_source_verification()

    def remember_comparison(self, key):
        self._verified_comparisons[key] = True
        if len(self._verified_comparisons) > 128:
            self._verified_comparisons.pop(next(iter(self._verified_comparisons)))

    def load_verified_comparison(self, job, kind, key):
        if comparison_key(job, kind) != key:
            raise ResultChangedError(RESULT_CHANGED)
        self.compare.load(job["source"], job[kind])
        if comparison_key(job, kind) != key:
            raise ResultChangedError(RESULT_CHANGED)
        self._displayed_artifact = {"job_id": job["id"], "kind": kind, "path": job[kind], "key": key}
        self.show_job_guidance(job)

    def source_verification_done(self, result):
        if self._closing or result["token"] != self._source_verification_token or result.get("cancelled"):
            return
        job = self.selected()
        if (not job or job["id"] != result["job_id"] or job.get(result["kind"]) != result["artifact"]):
            return
        if not result.get("ok"):
            if result.get("source_changed"):
                self.invalidate_source(job, result.get("error") or SOURCE_CHANGED)
            else:
                self.invalidate_result(job)
            return
        try:
            self.load_verified_comparison(job, result["kind"], result["key"])
            self.remember_comparison(result["key"])
        except SourceChangedError as exc:
            self.invalidate_source(job, str(exc))
        except (ResultChangedError, OSError):
            self.invalidate_result(job)
        except Exception as exc:
            self.status.setText(f"Playback error: {exc}")

    def watch_selected_source(self):
        if self._closing:
            return
        job = self.selected()
        if not job or job.get("source_changed") or _rejected_import(job):
            return
        if not self.guard_source(job):
            return
        displayed = self._displayed_artifact
        if displayed and displayed["job_id"] == job["id"]:
            try:
                if (job.get(displayed["kind"]) != displayed["path"]
                        or comparison_key(job, displayed["kind"]) != displayed["key"]):
                    raise ResultChangedError(RESULT_CHANGED)
            except SourceChangedError as exc:
                self.invalidate_source(job, str(exc))
            except ResultChangedError:
                self.invalidate_result(job)

    def current_settings(self):
        return {"scale": 2 if self.scale.currentIndex() == 0 else 4, "preset": self.preset.currentText(), "model": "nomos" if self.model.currentIndex() == 0 else "realesrgan", "provider": "cpu" if self.provider.currentIndex() == 0 else "coreml"}

    def update_preset_note(self, *_):
        self.preset_note.setText("Clean Compression: mild smoothing before learned restoration. Inspect for softened text." if self.preset.currentText() == "Clean Compression" else "Preserve Detail: learned spatial restoration. Check faces and small text in the preview.")

    def settings_changed(self, *_):
        job = self.selected()
        if job and job["status"] not in ("processing", "previewing", "queued"):
            self.cancel_source_verification()
            self._displayed_artifact = None
            job.update(self.current_settings())
            job.pop("preview", None)
            job.pop("preview_meta", None)
            if job["status"] == "complete":
                job["status"] = "ready"
            self.status.setText("Settings saved for this file. Generate a new preview before exporting.")
            self.refresh()
            if _rejected_import(job) or job.get("source_changed"):
                self.clear_comparison("Select Retry to verify the source")
                self.status.setText(job.get("error") or SOURCE_UNKNOWN)
                return
            if not self.guard_source(job):
                return
            try:
                self.compare.load(job["source"])
            except Exception as exc:
                self.status.setText(f"Settings saved. Playback error: {exc}")

    def make_preview(self):
        job = self.selected()
        if not job or self.worker:
            return
        if not self.guard_source(job):
            return
        job.update(self.current_settings())
        destination = self.cache / f"{job['id']}-{uuid.uuid4().hex[:8]}.mp4"
        self.preview_running = True
        self.launch(job, destination, True)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose export folder")
        if folder:
            self.output_directory = Path(folder)
            self.destination_label.setText(f"Exports: {folder}. Originals are preserved.")

    def start_batch(self):
        if self.worker:
            return
        settings = self.current_settings()
        for job in self.jobs:
            if job["status"] == "ready":
                if not self.guard_source(job):
                    continue
                for key, value in settings.items():
                    job.setdefault(key, value)
                job["status"] = "queued"
        self.batch_running = True
        self.refresh()
        self.next_job()

    def next_job(self):
        if self._closing:
            self.batch_running = False
            return
        if not self.batch_running or self.worker:
            return
        job = next((j for j in self.jobs if j["status"] == "queued"), None)
        if job is None:
            self.batch_running = False
            selected = self.selected()
            if selected and (selected.get("error") in (SOURCE_CHANGED, SOURCE_UNKNOWN, RESULT_CHANGED)
                    or (selected["status"] in {"failed", "cancelled"} and selected.get("preserved_artifacts"))):
                self.show_job_guidance(selected)
            else:
                self.status.setText("Batch finished. Select a file to review its export or retry a failed file.")
            return
        if not self.guard_source(job):
            QTimer.singleShot(0, self.next_job)
            return
        source = Path(job["source"])
        folder = self.output_directory or source.parent / "Magic Upscale"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            destination = folder / f"{source.stem}-magic-{job['scale']}x-{uuid.uuid4().hex[:8]}.mp4"
            self.launch(job, destination)
        except Exception as exc:
            job.update(status="failed", error=str(exc))
            self.refresh()
            QTimer.singleShot(0, self.next_job)

    def launch(self, job, destination, preview=False):
        self.cancel_source_verification()
        self.compare.pause()
        self.active_id = job["id"]
        if preview:
            job["_preview_return_status"] = job["status"]
        job["status"] = "previewing" if preview else "processing"
        job["error"] = ""
        self.worker = Worker(job, destination, preview)
        self.worker.progress.connect(self.on_progress)
        self.worker.finished_job.connect(self.job_done)
        self.worker.finished.connect(self.worker_stopped)
        self.preview_button.setEnabled(False)
        self.start_button.setEnabled(False)
        for control in (self.preset, self.scale, self.model, self.provider):
            control.setEnabled(False)
        self.progress.setValue(0)
        self.status.setText(f"{job['status'].capitalize()}: {job['name']}")
        self.refresh()
        self.worker.start()

    def on_progress(self, progress):
        if self._closing:
            return
        self.progress.setValue(int(max(0, min(1, progress.get("fraction") or 0)) * 1000))
        self.status.setText(f"{progress.get('phase','Processing')} · {progress.get('frames',0)} frames · Cancel remains available")

    def job_done(self, result):
        job = next((j for j in self.jobs if j["id"] == self.active_id), None)
        if not job:
            return
        if result.get("preserved_artifact"):
            record = {"path": result["preserved_artifact"], "kind": "preview" if self.preview_running else "output",
                      "verified": False, "reason": result.get("error", "Final verification did not finish.")}
            if not any(item["path"] == record["path"] for item in job.get("preserved_artifacts", [])):
                job.setdefault("preserved_artifacts", []).append(record)
        if result.get("source_changed") or job.get("source_changed"):
            preserved = result.get("path") or result.get("preserved_artifact")
            if preserved and not self.preview_running:
                job["output"] = preserved
            job.pop("_preview_return_status", None)
            self.invalidate_source(job)
            return
        if result["status"] == "complete":
            try:
                if (result.get("source_identity") != _check_source(job)
                        or not _valid_hash(result.get("source_sha256"))
                        or not _valid_result_meta(result.get("artifact_meta"))
                        or result["artifact_meta"]["source_sha256"] != result["source_sha256"]):
                    raise SourceChangedError(SOURCE_UNKNOWN)
            except SourceChangedError as exc:
                if not self.preview_running:
                    job["output"] = result["path"]
                job.pop("_preview_return_status", None)
                self.invalidate_source(job, str(exc))
                return
        completed_before_preview = (self.preview_running and job.pop("_preview_return_status", None) == "complete"
                                    and job.get("output") and Path(job["output"]).is_file())
        if result["status"] == "complete":
            kind = "preview" if self.preview_running else "output"
            job["source_sha256"] = result["source_sha256"]
            job[kind + "_meta"] = result["artifact_meta"]
            if self.preview_running:
                job.update(status="complete" if completed_before_preview else "ready", preview=result["path"])
            else:
                job.update(status="complete", output=result["path"])
            self.status.setText(f"{'Preview' if self.preview_running else 'Export'} verified in {result['seconds']:.1f}s. Audio and presentation timestamps checked.")
            self.progress.setValue(1000)
            if not self._closing and self.selected() and self.selected()["id"] == job["id"]:
                try:
                    key = comparison_key(job, kind)
                    self.load_verified_comparison(job, kind, key)
                    self.remember_comparison(key)
                    self.status.setText(f"{'Preview' if self.preview_running else 'Export'} verified in {result['seconds']:.1f}s. Audio and presentation timestamps checked.")
                except SourceChangedError as exc:
                    self.invalidate_source(job, str(exc))
                except ResultChangedError:
                    self.invalidate_result(job)
                except Exception as exc:
                    self.status.setText(f"Export saved. Playback error: {exc}")
        else:
            if result.get("preserved_artifact") and not self.preview_running:
                job["output"] = result["preserved_artifact"]
            job.update(status="complete" if completed_before_preview else result["status"], error=result.get("error", ""))
            self.status.setText(f"{result['status'].capitalize()}: {result.get('error','')}")
        self.refresh()

    def worker_stopped(self):
        if self.worker:
            self.worker.deleteLater()
        self.worker = None
        self.active_id = None
        self.preview_running = False
        if self._closing:
            self.batch_running = False
            return
        self.preview_button.setEnabled(True)
        self.start_button.setEnabled(True)
        for control in (self.preset, self.scale, self.model, self.provider):
            control.setEnabled(True)
        QTimer.singleShot(0, self.next_job)

    def cancel_selected(self):
        job = self.selected()
        if not job:
            return
        if job["id"] == self.active_id and self.worker:
            self.worker.cancel_event.set()
            self.status.setText("Cancelling after the current inference tile. Originals are preserved.")
        elif job["status"] in ("ready", "queued"):
            job["status"] = "cancelled"
            self.refresh()
            action = "The active export continues." if self.worker else "Select Retry to prepare a new attempt."
            self.status.setText(f"Cancelled: {job['name']}. {action}")

    def retry_selected(self):
        job = self.selected()
        if job and job["status"] in ("failed", "cancelled", "interrupted"):
            if job["id"] == self.active_id and self.worker:
                return
            self.cancel_source_verification()
            self._displayed_artifact = None
            try:
                info, identity = inspect_source(job["source"])
            except Exception as exc:
                job.update(status="failed", error=str(exc))
                self.clear_comparison("Source could not be re-imported")
                self.status.setText(str(exc))
                self.refresh()
                return
            job.update(status="ready", error="", info=info, source_identity=identity)
            for key in ("source_changed", "source_sha256", "preview", "preview_meta"):
                job.pop(key, None)
            self.refresh()
            self.select_job(self.list.currentRow())
            self.status.setText("Source verified for a new attempt. A new export filename will be used.")

    def remove_finished(self):
        self.cancel_source_verification()
        self._displayed_artifact = None
        self.jobs = [j for j in self.jobs if j["status"] not in ("complete", "cancelled")]
        self.refresh()
        if self.selected():
            self.select_job(self.list.currentRow())
        else:
            self.compare.close_readers()
            self.compare.left.clear_frame("Import a video to begin")
            self.compare.right.clear_frame("Generate a preview to compare")
            self.compare.position = self.compare.limit = 0.
            self.compare.slider.setRange(0, 0)
            self.compare.time_label.setText("0.00s / 0.00s")
            self.file_title.setText("Your video, restored locally")
            self.file_info.setText("Drop files here or import a batch. No account required.")
            self.progress.setValue(0)
            self.status.setText("Ready. Your videos stay on this device.")

    def save_queue(self):
        if getattr(self, "_queue_save_blocked", False):
            return
        path = self.data / "queue.json"
        temporary = self.data / f".queue-{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_text(json.dumps(self.jobs, indent=2))
            temporary.replace(path)
        except OSError as exc:
            self.status.setText(f"The queue could not be saved: {exc}. Keep this window open until exports finish.")
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _saved_job(self, value):
        """Validate local persistence before it reaches widgets or a worker."""
        if not isinstance(value, dict):
            raise ValueError("Invalid queue row")
        job = dict(value)
        for key in ("id", "name", "source", "status"):
            if not isinstance(job.get(key), str) or not job[key]:
                raise ValueError("Missing queue field: " + key)
        if job["status"] not in {"ready", "queued", "processing", "previewing", "complete", "cancelled", "failed", "interrupted"}:
            raise ValueError("Invalid queue status")
        for key in ("output", "preview", "error", "_preview_return_status"):
            if key in job and not isinstance(job[key], str):
                raise ValueError("Invalid queue field: " + key)
        if "source_identity" in job and not _valid_identity(job["source_identity"]):
            raise ValueError("Invalid saved source identity")
        if "source_sha256" in job and not _valid_hash(job["source_sha256"]):
            raise ValueError("Invalid saved source checksum")
        if "source_changed" in job and type(job["source_changed"]) is not bool:
            raise ValueError("Invalid saved source state")
        for key in ("preview_meta", "output_meta"):
            if key in job and not _valid_result_meta(job[key]):
                raise ValueError("Invalid saved result identity")
        if "preserved_artifacts" in job:
            values = job["preserved_artifacts"]
            if (not isinstance(values, list) or not all(isinstance(item, dict) and item.get("verified") is False
                    and item.get("kind") in {"preview", "output"}
                    and all(isinstance(item.get(key), str) and item[key] for key in ("path", "reason")) for item in values)):
                raise ValueError("Invalid saved unverified artifact")
        for key, default in self.current_settings().items():
            job.setdefault(key, default)
        if (type(job["scale"]) is not int or job["scale"] not in {2, 4}
                or job["preset"] not in ("Preserve Detail", "Clean Compression")
                or job["model"] not in ("nomos", "realesrgan")
                or job["provider"] not in ("cpu", "coreml")):
            raise ValueError("Invalid saved processing settings")
        info = job.setdefault("info", {})
        if not isinstance(info, dict) or ("audio" in info and not isinstance(info["audio"], list)):
            raise ValueError("Invalid saved video information")
        duration = info.get("duration")
        if duration is not None:
            try:
                valid_duration = type(duration) in (int, float) and math.isfinite(duration) and duration >= 0
            except OverflowError:
                valid_duration = False
            if not valid_duration:
                raise ValueError("Invalid saved duration")
        return job

    def restore_queue(self):
        path = self.data / "queue.json"
        invalid = False
        self.jobs = []
        try:
            values = json.loads(path.read_text())
            if not isinstance(values, list):
                raise ValueError("Invalid queue document")
            seen = set()
            for value in values:
                try:
                    j = self._saved_job(value)
                    if j["id"] in seen:
                        raise ValueError("Duplicate queue identifier")
                except (ValueError, TypeError):
                    invalid = True
                    continue
                seen.add(j["id"])
                old_preview_status = j.pop("_preview_return_status", None)
                if (j["status"] == "previewing" and old_preview_status == "complete"
                        and j.get("output") and Path(j["output"]).is_file()):
                    j.update(status="complete", error="Preview generation was interrupted. Your completed export is preserved.")
                elif j["status"] in ("processing", "previewing", "queued"):
                    j.update(status="interrupted", error="The application closed before this attempt completed. Retry to create a new output.")
                elif j["status"] == "complete" and (not j.get("output") or not Path(j["output"]).is_file()):
                    j.update(status="failed", error="The saved export is no longer at its recorded path. Retry to create a new output.")
                self.jobs.append(j)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            invalid = True
        if invalid and path.exists():
            try:
                backup = self.data / f"queue-invalid-{uuid.uuid4().hex}.json"
                path.rename(backup)
                self.status.setText(f"Some saved queue entries could not be restored. The original queue is preserved at {backup}.")
            except OSError as exc:
                self._queue_save_blocked = True
                self.status.setText(f"The saved queue is damaged and could not be backed up: {exc}. It has been preserved.")
        self.refresh()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.import_files([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            answer = QMessageBox.question(self, "Cancel active job?", "An export is running. Cancel it and close? Originals will be preserved.")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            # The confirmation dialog runs a nested Qt loop; an export can
            # finish and clear self.worker while the dialog is still open.
            if self.worker and self.worker.isRunning():
                self.worker.cancel_event.set()
                self.worker.wait()
        self._closing = True
        self.source_watch.stop()
        self.cancel_source_verification()
        if self.source_verifier:
            verifier = self.source_verifier
            verifier.wait()
            verifier.deleteLater()
            self.source_verifier = None
        self.compare.close_readers()
        self.save_queue()
        super().closeEvent(event)


def attach_smoke_output(window, output):
    """Seed only an existing receipt; background verification still gates UI."""
    job = window.jobs[-1]
    output = Path(output).resolve()
    sidecar = Path(str(output) + ".receipt.json")
    identity = _result_identity(sidecar)
    if identity["bytes"] > 1024 * 1024:
        raise ResultChangedError(RESULT_CHANGED)
    with sidecar.open("rb") as handle:
        raw = handle.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or _result_identity(sidecar) != identity:
        raise ResultChangedError(RESULT_CHANGED)
    receipt = json.loads(raw)
    if not _valid_hash(receipt.get("source_sha256")) or not _valid_hash(receipt.get("output_sha256")):
        raise ResultChangedError(RESULT_CHANGED)
    job.update(output=str(output), status="complete", source_sha256=receipt["source_sha256"],
               output_meta={"source_sha256": receipt["source_sha256"], "sha256": receipt["output_sha256"],
                            "identity": _result_identity(output), "receipt_identity": identity,
                            "receipt_sha256": hashlib.sha256(raw).hexdigest()})
    window.refresh()
    window.list.setCurrentRow(len(window.jobs) - 1)
    window.select_job(window.list.currentRow())


class SmokeCapture:
    """Diagnostic capture waits for verified state, then checks painted pixels."""
    def __init__(self, window, destination, expected_output, done, timeout=30.):
        self.window, self.destination, self.done = window, Path(destination), done
        self.expected_output = Path(expected_output).resolve() if expected_output else None
        self.job_id = window.selected()["id"] if window.selected() else None
        self.deadline = time.monotonic() + timeout
        self.finished = False
        self.key = None
        self.timer = QTimer(window)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.poll)
        self.timer.start()

    def ready(self):
        window, job = self.window, self.window.selected()
        if window._closing or not job or job["id"] != self.job_id:
            raise ValueError("The requested smoke source is no longer selected.")
        _check_source(job)
        if job["status"] == "failed":
            raise ValueError(job.get("error") or "The smoke source or result failed validation.")
        if self.expected_output:
            if (job.get("output") is None or Path(job["output"]).resolve() != self.expected_output
                    or job["status"] != "complete"):
                raise ValueError("The requested smoke export is not the current completed output.")
            if window.source_verifier or window._pending_source_verification:
                return False
            key = comparison_key(job, "output")
            displayed = window._displayed_artifact
            if (not displayed or displayed["job_id"] != job["id"] or displayed["kind"] != "output"
                    or displayed["key"] != key or window.compare.result is None):
                return False
            if self.key is not None and key != self.key:
                raise ResultChangedError(RESULT_CHANGED)
        else:
            key = None
        if window.compare.original is None or window.compare.original_path != Path(job["source"]):
            return False
        return key if key is not None else True

    def finish(self, code, error=None):
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        if error:
            self.window.status.setText(f"Desktop smoke failed: {error}")
            print(json.dumps({"ui_smoke_error": str(error)}), file=sys.stderr)
        self.done(code)

    def poll(self):
        if self.finished:
            return
        try:
            if time.monotonic() >= self.deadline:
                raise TimeoutError("Timed out waiting for the verified desktop comparison.")
            state = self.ready()
            if not state:
                return
            self.key = state if isinstance(state, str) else None
            self.window.compare.seek(min(.8, self.window.compare.limit))
            # Delayed-video containers can legitimately have no frame at .8s.
            if self.window.compare.left.rgb is None:
                instant = self.window.compare.original.next_frame_time()
                if instant is not None:
                    self.window.compare.seek(instant)
            self.timer.stop()
            QTimer.singleShot(200, self.capture)
        except Exception as exc:
            self.finish(1, exc)

    def capture(self):
        if self.finished:
            return
        try:
            if time.monotonic() >= self.deadline or not self.ready():
                raise TimeoutError("The verified comparison changed before capture.")
            comparison = self.window.compare
            if comparison.left.rgb is None or (self.expected_output and comparison.right.rgb is None):
                raise ValueError("The requested desktop frames did not decode.")
            if comparison.output_label.text().startswith("Playback error:"):
                raise ValueError(comparison.output_label.text())
            picture = self.window.grab()
            if picture.isNull() or not picture.save(str(self.destination), "PNG"):
                raise OSError("The desktop PNG could not be saved.")
            with self.destination.open("rb") as handle:
                if handle.read(8) != b"\x89PNG\r\n\x1a\n":
                    raise OSError("The saved desktop image is not a PNG.")
            if not self.ready():
                raise ValueError("The verified comparison changed while saving the PNG.")
            self.finish(0)
        except Exception as exc:
            self.finish(1, exc)


def run(args):
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Magic Upscale")
    app.setOrganizationName("Magic Hour")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = MainWindow()
    window.show()
    if args.files:
        window.import_files(args.files)
    if args.ui_smoke_output:
        try:
            if not args.files or not args.ui_smoke_output.is_file():
                raise ValueError("The requested smoke export is missing, or no source was supplied.")
            attach_smoke_output(window, args.ui_smoke_output)
        except Exception as exc:
            print(json.dumps({"ui_smoke_error": str(exc)}), file=sys.stderr)
            window.close()
            return 1
    if args.ui_smoke_screenshot:
        def finish(code):
            window.close()
            app.exit(code)
        window._smoke_capture = SmokeCapture(window, args.ui_smoke_screenshot, args.ui_smoke_output, finish)
    return app.exec()

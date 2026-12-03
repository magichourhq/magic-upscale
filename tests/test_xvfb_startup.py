"""Real pipe/socket startup regressions; no application or model inference."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

from scripts.desktop_journey import wait_for_owned_x11


class Alive:
    returncode = None
    def poll(self):
        return self.returncode


@pytest.fixture
def pipe():
    read_fd, write_fd = os.pipe()
    yield read_fd, write_fd
    for fd in (read_fd, write_fd):
        try:
            os.close(fd)
        except OSError:
            pass


def consumer(read_fd, directory, timeout=1):
    outcome, finished = {}, threading.Event()
    def run():
        try:
            outcome["value"] = wait_for_owned_x11(read_fd, Alive(), timeout, directory)
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            finished.set()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return outcome, finished, thread


def test_separate_digit_writes_do_not_complete_startup_until_newline(pipe, tmp_path):
    read_fd, write_fd = pipe
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(tmp_path / "X42"))
        server.listen()
        outcome, finished, thread = consumer(read_fd, tmp_path)
        os.write(write_fd, b"4")
        assert not finished.wait(.03)
        os.write(write_fd, b"2")
        assert not finished.wait(.03)
        os.write(write_fd, b"\n")
        assert finished.wait(1)
        thread.join(1)
        assert not thread.is_alive() and "error" not in outcome
        assert outcome["value"]["display"] == ":42"
        assert outcome["value"]["announcement"] == "42\n"
        assert outcome["value"]["unix_socket_connected"] is True


def test_complete_line_waits_for_actual_unix_socket_connection(pipe, tmp_path):
    read_fd, write_fd = pipe
    os.write(write_fd, b"42\n")
    outcome, finished, thread = consumer(read_fd, tmp_path)
    assert not finished.wait(.03)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(tmp_path / "X42"))
        server.listen()
        assert finished.wait(1)
        accepted, _ = server.accept()
        accepted.close()
    thread.join(1)
    assert "error" not in outcome
    assert outcome["value"]["server_alive"] is True


@pytest.mark.parametrize("partial", [b"", b"42"])
def test_eof_without_complete_newline_is_rejected(pipe, tmp_path, partial):
    read_fd, write_fd = pipe
    os.write(write_fd, partial)
    os.close(write_fd)
    with pytest.raises(RuntimeError, match="pipe closed before newline"):
        wait_for_owned_x11(read_fd, Alive(), .1, tmp_path)


@pytest.mark.parametrize("bad", [b"\n", b"-1\n", b" 42\n", b"42\nextra", b"42\n\n", b"\xff\n", b"4" * 33])
def test_malformed_or_oversized_display_announcement_is_rejected(pipe, tmp_path, bad):
    read_fd, write_fd = pipe
    os.write(write_fd, bad)
    with pytest.raises(RuntimeError, match="malformed|oversized"):
        wait_for_owned_x11(read_fd, Alive(), .1, tmp_path)


def test_partial_open_pipe_has_bounded_deadline(pipe, tmp_path):
    read_fd, write_fd = pipe
    os.write(write_fd, b"42")
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out.*newline"):
        wait_for_owned_x11(read_fd, Alive(), .05, tmp_path)
    assert time.monotonic() - started < .5


def test_complete_line_without_socket_has_same_bounded_deadline(pipe, tmp_path):
    read_fd, write_fd = pipe
    os.write(write_fd, b"42\n")
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="UNIX display socket did not become ready"):
        wait_for_owned_x11(read_fd, Alive(), .05, tmp_path)
    assert time.monotonic() - started < .5


def test_exited_process_is_rejected_even_with_valid_buffered_announcement(pipe, tmp_path):
    read_fd, write_fd = pipe
    os.write(write_fd, b"42\n")
    process = Alive()
    process.returncode = 3
    with pytest.raises(RuntimeError, match="exited.*exit 3"):
        wait_for_owned_x11(read_fd, process, .1, tmp_path)


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("Xvfb") or not shutil.which("xdpyinfo"), reason="Existing Linux Xvfb/xdpyinfo required; no install")
@pytest.mark.parametrize("attempt", range(6))
def test_actual_owned_xvfb_starts_accepts_x11_client_and_is_reaped(tmp_path, attempt):
    read_fd, write_fd = os.pipe2(os.O_CLOEXEC)
    process = None
    try:
        with (tmp_path / f"xvfb-{attempt}.log").open("wb") as log:
            process = subprocess.Popen(["Xvfb", "-displayfd", str(write_fd), "-screen", "0", "320x180x24",
                                        "-nolisten", "tcp", "-noreset"], pass_fds=(write_fd,),
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            os.close(write_fd)
            write_fd = None
            readiness = wait_for_owned_x11(read_fd, process, 5)
            assert readiness["announcement"].endswith("\n") and readiness["unix_socket_connected"]
            result = subprocess.run(["xdpyinfo", "-display", readiness["display"]], stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, timeout=3)
            assert result.returncode == 0, result.stderr.decode(errors="replace")
            assert process.poll() is None
    finally:
        os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)
        if process is not None:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            assert not Path(f"/proc/{process.pid}").exists()

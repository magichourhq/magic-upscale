"""Bounded displayfd framing and real owned-Xvfb startup regressions.

These exercise test-control startup, not application inference or a complete
offline install. Real Xvfb loops use a private /tmp and network namespace.
"""
from __future__ import annotations

from contextlib import suppress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time

import pytest

from scripts import offline_install_test as offline


class Alive:
    def poll(self):
        return None


@pytest.fixture
def pipe():
    descriptors = os.pipe2(os.O_CLOEXEC)
    yield descriptors
    for descriptor in descriptors:
        with suppress(OSError):
            os.close(descriptor)


def test_display_digits_and_newline_can_arrive_in_separate_writes(pipe):
    read_fd, write_fd = pipe
    with tempfile.TemporaryDirectory(prefix="mu-xvfb-") as directory:
        socket_path = Path(directory) / "X42"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(socket_path))
            listener.listen(1)

            def write_notification():
                for part in (b"4", b"2", b"\n"):
                    os.write(write_fd, part)
                    time.sleep(0.02)

            writer = threading.Thread(target=write_notification)
            writer.start()
            try:
                assert offline.wait_for_xvfb_display(read_fd, Alive(), 1, Path(directory)) == ("42", socket_path)
            finally:
                writer.join(timeout=1)
            assert not writer.is_alive()


@pytest.mark.parametrize("partial", [b"", b"42"])
def test_eof_before_newline_is_rejected(pipe, partial):
    read_fd, write_fd = pipe
    os.write(write_fd, partial)
    os.close(write_fd)
    with pytest.raises(RuntimeError, match="closed displayfd before a complete display line"):
        offline.wait_for_xvfb_display(read_fd, Alive(), 0.2)


def test_unterminated_notification_times_out(pipe):
    read_fd, write_fd = pipe
    os.write(write_fd, b"42")
    with pytest.raises(RuntimeError, match="complete display line within"):
        offline.wait_for_xvfb_display(read_fd, Alive(), 0.03)


def test_server_exit_is_detected_without_waiting_for_timeout(pipe):
    class Exited:
        def poll(self):
            return 7

    with pytest.raises(RuntimeError, match="exited with status 7 before display readiness"):
        offline.wait_for_xvfb_display(pipe[0], Exited(), 10)


@pytest.mark.parametrize("payload", [b"bad\n", b"42\nextra", b"\xff\n"])
def test_malformed_display_notification_is_rejected(pipe, payload):
    os.write(pipe[1], payload)
    with pytest.raises(RuntimeError, match="invalid display line"):
        offline.wait_for_xvfb_display(pipe[0], Alive(), 0.2)


def test_overlong_unterminated_notification_is_rejected(pipe):
    os.write(pipe[1], b"4" * 65)
    with pytest.raises(RuntimeError, match="overlong display line"):
        offline.wait_for_xvfb_display(pipe[0], Alive(), 0.2)


def test_complete_notification_waits_for_connectable_unix_listener(pipe):
    os.write(pipe[1], b"42\n")
    with tempfile.TemporaryDirectory(prefix="mu-xvfb-") as directory:
        stop = threading.Event()
        socket_path = Path(directory) / "X42"

        def delayed_listener():
            time.sleep(0.04)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(socket_path))
                listener.listen(1)
                stop.wait(1)

        server = threading.Thread(target=delayed_listener)
        server.start()
        try:
            assert offline.wait_for_xvfb_display(pipe[0], Alive(), 1, Path(directory)) == ("42", socket_path)
        finally:
            stop.set()
            server.join(timeout=1)
        assert not server.is_alive()


def test_missing_unix_listener_has_a_bounded_timeout(pipe):
    os.write(pipe[1], b"42\n")
    with tempfile.TemporaryDirectory(prefix="mu-xvfb-") as directory:
        with pytest.raises(RuntimeError, match="UNIX display was not ready within"):
            offline.wait_for_xvfb_display(pipe[0], Alive(), 0.03, Path(directory))


def test_ten_real_owned_xvfb_startups_in_private_tmp(tmp_path):
    for name in ("/usr/bin/bwrap", "/usr/bin/Xvfb", "/usr/bin/python3"):
        if not Path(name).is_file():
            pytest.skip("Real isolated Xvfb fixture tool genuinely unavailable: " + name)
    shutil.copyfile(Path(offline.__file__), tmp_path / "harness.py")
    (tmp_path / "repeat.py").write_text('''
import json, os, pathlib, runpy, socket, subprocess, tempfile, time
wait = runpy.run_path("/test/harness.py", run_name="startup_test")["wait_for_xvfb_display"]
rows = []
for index in range(10):
    with tempfile.TemporaryDirectory(prefix="owned-startup-", dir="/tmp") as directory:
        read_fd, write_fd = os.pipe2(os.O_CLOEXEC)
        process = None
        started = time.monotonic()
        try:
            with open(f"/test/xvfb-{index}.stdout.log", "w") as out, open(f"/test/xvfb-{index}.stderr.log", "w") as error:
                process = subprocess.Popen(["/usr/bin/Xvfb", "-displayfd", str(write_fd), "-screen", "0", "1280x900x24", "-nolisten", "tcp", "-noreset", "-ac"], stdin=subprocess.DEVNULL, stdout=out, stderr=error, pass_fds=(write_fd,), cwd=directory, env={**os.environ, "TMPDIR": directory}, start_new_session=True)
                os.close(write_fd)
                write_fd = -1
                display, unix_path = wait(read_fd, process, timeout=3)
                time.sleep(0.03)
                assert process.poll() is None
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(0.5)
                    probe.connect(str(unix_path))
                rows.append({"iteration": index, "pid": process.pid, "display": display, "ready_seconds": time.monotonic()-started, "second_unix_connection": True})
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                try:
                    code = process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    code = process.wait(timeout=3)
                if rows and rows[-1]["iteration"] == index:
                    rows[-1].update(exit_code=code, reaped=True)
            os.close(read_fd)
            if write_fd >= 0:
                os.close(write_fd)
pathlib.Path("/test/result.json").write_text(json.dumps(rows))
''')
    command = ["/usr/bin/bwrap", "--die-with-parent", "--unshare-net", "--unshare-pid", "--tmpfs", "/"]
    for name in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc"):
        if Path(name).exists():
            command.extend(["--ro-bind", name, name])
    command.extend(["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home",
                    "--dir", os.environ["HOME"], "--dir", "/test", "--bind", str(tmp_path), "/test",
                    "--chdir", "/test", "/usr/bin/python3", "-I", "-S", "/test/repeat.py"])
    result = subprocess.run(command, capture_output=True, text=True, timeout=30,
                            env={"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
    assert result.returncode == 0, result.stderr
    rows = json.loads((tmp_path / "result.json").read_text())
    assert len(rows) == 10
    assert all(row["reaped"] and row["exit_code"] == 0 and row["second_unix_connection"] for row in rows)
    assert all(row["ready_seconds"] < 3 for row in rows)
    for path in tmp_path.glob("xvfb-*.stderr.log"):
        assert "Cannot write display number" not in path.read_text()

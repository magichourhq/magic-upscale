"""Bounded exec-origin accounting and actual temporary-root cleanup regressions.

The real strace controls execute only system Python and a tiny copied /bin/true;
they validate the verifier, not application/model clean-install completion.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

import pytest

from scripts import offline_install_test as offline


def record(lines):
    return {"name": "controlled-test", **offline.account_exec_trace(lines)}


def initial(executable, pid=31):
    return f'{pid} execve({json.dumps(str(executable))}, ["app"], 0x1234 /* 1 var */) = 0'


def test_failed_external_attempts_are_retained_without_claiming_execution(tmp_path):
    executable = tmp_path / "install/app"
    value = record([initial(executable),
                    '32 execve("/usr/bin/dbus-launch", ["dbus-launch"], 0x0) = -1 ENOENT (No such file or directory)',
                    '32 execve("/bin/dbus-launch", ["dbus-launch"], 0x0) = -1 EACCES (Permission denied)'])
    offline.validate_exec_origins(value, executable.parent, executable)
    assert value["exec_paths"] == value["successful_exec_paths"] == [str(executable)]
    assert [(item["pid"], item["path"], item["return_code"], item["errno"], item["errno_number"])
            for item in value["failed_exec_attempts"]] == [
                (32, "/usr/bin/dbus-launch", -1, "ENOENT", 2),
                (32, "/bin/dbus-launch", -1, "EACCES", 13)]
    assert value["exec_origin_violations"] == []


@pytest.mark.parametrize("target", ["/usr/bin/python3", "relative-helper", "../outside/helper"])
def test_successful_external_or_relative_descendant_is_rejected(tmp_path, target):
    executable = tmp_path / "install/app"
    value = record([initial(executable), initial(target, pid=32)])
    with pytest.raises(RuntimeError, match="outside the extracted app runtime"):
        offline.validate_exec_origins(value, executable.parent, executable)
    assert value["exec_origin_violations"][0]["pid"] == 32
    assert value["exec_origin_violations"][0]["outcome"] == "succeeded"


def test_successful_internal_symlink_escape_is_rejected(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    (install / "helper").symlink_to(tmp_path / "outside")
    executable = install / "app"
    value = record([initial(executable), initial(install / "helper", pid=32)])
    with pytest.raises(RuntimeError, match="outside the extracted app runtime"):
        offline.validate_exec_origins(value, install, executable)


def test_interleaved_unfinished_execs_pair_by_pid_and_preserve_outcomes(tmp_path):
    executable = tmp_path / "install/app"
    value = record([initial(executable),
        f'32 execve({json.dumps(str(executable))}, ["app"], 0x0 <unfinished ...>',
        '33 execve("/usr/bin/missing", ["missing"], 0x0 <unfinished ...>',
        '33 <... execve resumed>) = -1 ENOENT (No such file or directory)',
        '32 <... execve resumed>) = 0'])
    offline.validate_exec_origins(value, executable.parent, executable)
    assert value["exec_parse_errors"] == []
    assert [(item["pid"], item["outcome"]) for item in value["exec_attempts"]] == [
        (31, "succeeded"), (32, "succeeded"), (33, "failed")]
    assert value["failed_exec_attempts"][0]["line_numbers"] == [3, 4]
    assert len(value["exec_calls"]) == 5


def test_successful_resumed_external_exec_is_rejected(tmp_path):
    executable = tmp_path / "install/app"
    value = record([initial(executable),
        '32 execve("/usr/bin/external", ["external"], 0x0 <unfinished ...>',
        '32 <... execve resumed>) = 0'])
    with pytest.raises(RuntimeError, match="outside the extracted app runtime"):
        offline.validate_exec_origins(value, executable.parent, executable)


def test_execveat_failures_are_recorded_but_successful_fd_origins_fail_closed(tmp_path):
    executable = tmp_path / "install/app"
    value = record([initial(executable),
        '32 execveat(AT_FDCWD, "/usr/bin/missing", ["missing"], 0x0, 0) = -1 ENOENT (No such file or directory)'])
    offline.validate_exec_origins(value, executable.parent, executable)
    assert value["failed_exec_attempts"][0]["syscall"] == "execveat"
    assert value["failed_exec_attempts"][0]["path"] == "/usr/bin/missing"
    value = record([initial(executable),
        f'32 execveat(3</test/install>, {json.dumps(str(executable))}, ["app"], 0x0, AT_EMPTY_PATH) = 0'])
    with pytest.raises(RuntimeError, match="unresolvable executable origin"):
        offline.validate_exec_origins(value, executable.parent, executable)


@pytest.mark.parametrize("tail", [
    ['32 execve("/usr/bin/missing", ["missing"], 0x0 <unfinished ...>'],
    ['32 <... execve resumed>) = 0'],
    ['32 execve("/usr/bin/missing", ["missing"], 0x0) = ?'],
    ['32 execve("/usr/bin/missing"..., ["missing"], 0x0) = -1 ENOENT (No such file or directory)'],
    ['execve("/usr/bin/missing", ["missing"], 0x0) = -1 ENOENT (No such file or directory)'],
    ['32 execve("/usr/bin/missing", ["missing"], 0x0 <unfinished ...>', '32 <... execveat resumed>) = -1 ENOENT (No such file or directory)'],
    ['32 execve("/usr/bin/missing", ["missing"], 0x0 <unfinished ...>', '32 execve("/usr/bin/other", ["other"], 0x0) = -1 ENOENT (No such file or directory)'],
], ids=["unfinished", "orphan-resume", "unknown-result", "truncated-path", "missing-pid", "wrong-resume", "replaced-pending"])
def test_unresolvable_evidence_never_becomes_an_allowed_failed_attempt(tmp_path, tail):
    executable = tmp_path / "install/app"
    value = record([initial(executable), *tail])
    assert value["exec_parse_errors"]
    with pytest.raises(RuntimeError, match="unresolvable executable trace"):
        offline.validate_exec_origins(value, executable.parent, executable)


def test_initial_native_exec_must_actually_succeed(tmp_path):
    executable = tmp_path / "install/app"
    value = record([f'31 execve({json.dumps(str(executable))}, [], 0x0) = -1 ENOENT (No such file or directory)', initial(executable, pid=32)])
    with pytest.raises(RuntimeError, match="successful initial exec"):
        offline.validate_exec_origins(value, executable.parent, executable)


def test_quoted_executable_path_is_decoded_without_evaluating_code(tmp_path):
    executable = tmp_path / 'install/app"quoted'
    value = record([initial(executable)])
    offline.validate_exec_origins(value, executable.parent, executable)
    assert value["exec_paths"] == [str(executable)]


def test_result_like_text_in_argv_does_not_replace_real_exec_result(tmp_path):
    executable = tmp_path / "install/app"
    value = record([f'31 execve({json.dumps(str(executable))}, ["video) = -1 ENOENT"], 0x0) = 0'])
    offline.validate_exec_origins(value, executable.parent, executable)
    assert value["exec_attempts"][0]["result"] == "0"


def test_unfinished_execveat_failure_is_paired_and_retained(tmp_path):
    executable = tmp_path / "install/app"
    value = record([initial(executable),
        '32 execveat(AT_FDCWD, "/usr/bin/missing", ["missing"], 0x0, 0 <unfinished ...>',
        '32 <... execveat resumed>) = -1 ENOENT (No such file or directory)'])
    offline.validate_exec_origins(value, executable.parent, executable)
    assert value["failed_exec_attempts"][0]["syscall"] == "execveat"
    assert value["failed_exec_attempts"][0]["path"] == "/usr/bin/missing"
    assert value["failed_exec_attempts"][0]["errno"] == "ENOENT"


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("strace"), reason="Existing Linux strace required; no install")
@pytest.mark.parametrize("execute_external", [False, True], ids=["failed-attempt-only", "successful-external-descendant"])
def test_actual_strace_distinguishes_failed_attempt_from_executed_child(tmp_path, execute_external):
    outside = tmp_path / "external-true"
    shutil.copyfile("/bin/true", outside)
    outside.chmod(0o700)
    trace = tmp_path / "real.strace"
    code = '''import os,sys
child=os.fork()
if child == 0:
    try:
        os.execv(sys.argv[1], ["missing"])
    except FileNotFoundError:
        if sys.argv[2]:
            os.execv(sys.argv[2], ["external-true"])
        os._exit(0)
_,status=os.waitpid(child,0)
sys.exit(os.waitstatus_to_exitcode(status))
'''
    result = subprocess.run(["/usr/bin/strace", "-f", "-s", "256", "-e", "trace=process", "-o", str(trace),
                             "/usr/bin/python3", "-I", "-S", "-c", code,
                             str(tmp_path / "absent"), str(outside) if execute_external else ""],
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()
    value = record(trace.read_text().splitlines())
    assert value["exec_parse_errors"] == []
    failed = value["failed_exec_attempts"]
    assert len(failed) == 1 and failed[0]["errno"] == "ENOENT"
    assert failed[0]["path"] == str(tmp_path / "absent")
    assert failed[0]["pid"] != value["exec_attempts"][0]["pid"]
    # /usr is only this control's allowed system runtime, not an app claim.
    if execute_external:
        with pytest.raises(RuntimeError, match="outside the extracted app runtime"):
            offline.validate_exec_origins(value, Path("/usr"), Path("/usr/bin/python3"))
        assert value["exec_origin_violations"][0]["path"] == str(outside)
    else:
        offline.validate_exec_origins(value, Path("/usr"), Path("/usr/bin/python3"))
        assert value["exec_paths"] == ["/usr/bin/python3"]


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("strace") or not Path("/bin/dash").is_file(), reason="Existing Linux strace and dash required; no install")
def test_actual_inside_install_shebang_helper_cannot_bypass_native_allowlist(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    executable, helper = install / "native-shell", install / "helper"
    shutil.copyfile("/bin/dash", executable)
    executable.chmod(0o700)
    helper.write_text("#!/bin/dash\nexit 0\n")
    helper.chmod(0o700)
    trace = tmp_path / "shebang.strace"
    result = subprocess.run(["/usr/bin/strace", "-f", "-s", "256", "-e", "trace=process", "-o", str(trace),
                             str(executable), "-c", 'exec "$1"', "control", str(helper)],
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()
    value = record(trace.read_text().splitlines())
    assert value["exec_parse_errors"] == []
    assert value["successful_exec_paths"] == [str(executable), str(helper)]
    assert all(Path(path).resolve().is_relative_to(install) for path in value["successful_exec_paths"])
    with pytest.raises(RuntimeError, match="pre-attested native executable allowlist"):
        offline.validate_exec_origins(value, install, executable)
    assert value["exec_origin_violations"][0]["path"] == str(helper)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-only host harness")
@pytest.mark.parametrize("leave_workspace", [False, True], ids=["failed-validation-cleaned", "cleanup-not-completed"])
def test_host_receipt_checks_actual_temporary_root_after_validation_failure(tmp_path, monkeypatch, leave_workspace):
    """Create, copy, and remove the host workspace with a simulated child."""
    archive = tmp_path / "control.tar"
    with tarfile.open(archive, "w"):
        pass
    fixture_lock = tmp_path / "fixture-lock.json"
    fixture_lock.write_text(json.dumps({"fixtures": [{
        "path": archive.name,
        "sha256": sha256(archive.read_bytes()).hexdigest(),
        "metadata": {
            "streams": [{
                "codec_type": "video",
                "width": 2,
                "height": 2,
                "time_base": "1/1",
                "duration_ts": 1,
            }],
            "presentation_frames": [{"media_type": "video", "best_effort_timestamp": 0}],
        },
    }]}))
    # The simulated child never launches these executables.
    monkeypatch.setattr(offline.shutil, "which", lambda tool, *, path: f"/usr/bin/{tool}")
    monkeypatch.setenv("HOME", "/home/receipt-control")
    results = tmp_path / "receipts"
    left = []
    if leave_workspace:
        class IncompleteCleanup:
            def __init__(self, **kwargs):
                self.path = tempfile.mkdtemp(**kwargs)
                left.append(self.path)
            def __enter__(self):
                return self.path
            def __exit__(self, *args):
                pass
        monkeypatch.setattr(offline.tempfile, "TemporaryDirectory", IncompleteCleanup)

    class FailedValidationChild:
        pid = 87654321
        returncode = None
        def __init__(self, argv, **kwargs):
            workspace = Path(argv[argv.index("--bind") + 1])
            artifacts = workspace / "artifacts"
            artifacts.mkdir()
            offline.write_json(artifacts / "offline-install-receipt.json", {"status": "failed", "error": "controlled validation failure"})
        def wait(self, timeout=None):
            self.returncode = 1
            return self.returncode
    monkeypatch.setattr(offline.subprocess, "Popen", FailedValidationChild)
    monkeypatch.setattr(sys, "argv", [
        "offline_install_test.py", "--artifact", str(archive),
        "--fixtures", str(tmp_path), "--fixture-lock", str(fixture_lock),
        "--fixture", archive.name, "--results", str(results),
    ])
    try:
        assert offline.main() == 1
        receipt = json.loads(next(results.glob("*/host-receipt.json")).read_text())
        assert receipt["status"] == "failed" and receipt["error"] == "controlled validation failure"
        assert receipt["namespace_process"]["reaped"] is True
        cleanup = receipt["temporary_cleanup"]
        assert Path(cleanup["workspace"]).exists() is leave_workspace
        assert cleanup["root_exists_after_context_exit"] is leave_workspace
        assert receipt["temporary_install_and_profile_removed"] is (not leave_workspace)
        assert ("cleanup_error" in receipt) is leave_workspace
    finally:
        for path in left:
            shutil.rmtree(path)

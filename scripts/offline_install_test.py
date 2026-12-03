#!/usr/bin/env python3
"""Verify a built Linux tarball in a clean profile and network namespace.

Developer-side dependencies are Python's standard library, bwrap and strace.
The application must execute its own bundled native runtime. No installs,
developer venv, user profile, model cache, account or paid service is used.
Run only after packaging has produced the final tarball.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import errno
from fractions import Fraction
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_NAMES = ["compressed-phone.mp4", "cgi-face.mp4", "synthetic-product-text.mp4"]
MODEL_PACKS = [("nomos", 2, "nomos-2x"), ("nomos", 4, "nomos-4x"), ("realesrgan", 4, ".")]
MASKED_HOST_ROOTS = ["/run", "/root", "/opt", "/usr/local", "/mnt", "/media", "/srv", "/var/tmp"]
READ_ONLY_OS_ROOTS = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/sys"]


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def write_json(path: Path, content: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(content, indent=2) + "\n")
    temporary.replace(path)


def clean_environment() -> dict[str, str]:
    # Preserve HOME's actual value. bwrap overlays that same pathname with an
    # empty tmpfs profile. Do not forward credentials or developer import paths.
    if "HOME" not in os.environ:
        raise RuntimeError("HOME is unset; supply a normal login environment without remapping it")
    home_path = Path(os.environ["HOME"])
    if not home_path.is_absolute() or home_path.parent != Path("/home"):
        raise RuntimeError("This Linux harness expects the unchanged HOME pathname directly beneath /home")
    return {
        "HOME": os.environ["HOME"],
        "PATH": "/usr/bin:/bin",
        "PWD": "/test",  # bwrap --chdir sets this same value.
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
        "XDG_DATA_HOME": str(home_path / ".local/share"),
        "XDG_CONFIG_HOME": str(home_path / ".config"),
        "XDG_CACHE_HOME": str(home_path / ".cache"),
        "XDG_RUNTIME_DIR": "/tmp/magic-upscale-runtime",
        "TMPDIR": "/tmp",
        "PYTHONNOUSERSITE": "1", "PYTHONSAFEPATH": "1",
        "QT_QPA_PLATFORM": "offscreen",
        "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2",
        "MKL_NUM_THREADS": "2", "NUMEXPR_NUM_THREADS": "2",
    }


def namespace_prefix(environment: dict[str, str]) -> list[str]:
    # A readonly bind of / cannot create absent /test and /bundle mountpoints.
    # A new tmpfs root also prevents aliases to developer files outside /home.
    command = ["/usr/bin/bwrap", "--die-with-parent", "--unshare-net", "--unshare-pid", "--tmpfs", "/"]
    for os_root in READ_ONLY_OS_ROOTS:
        if Path(os_root).exists():
            command.extend(["--ro-bind", os_root, os_root])
    command.extend(["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/home", "--tmpfs", "/tmp",
                    "--dir", environment["HOME"]])
    for host_root in MASKED_HOST_ROOTS:
        command.extend(["--tmpfs", host_root])
    return command


def network_proof(config: dict, stage: str) -> dict:
    interfaces = socket.if_nameindex()
    route = Path("/proc/net/route").read_text()
    ipv6_route = Path("/proc/net/ipv6_route").read_text()
    namespace = os.readlink("/proc/self/ns/net")
    if namespace == config["host_network_namespace"]:
        raise RuntimeError("Network namespace did not change")
    if any(name != "lo" for _, name in interfaces):
        raise RuntimeError(f"An external network interface is visible: {interfaces}")
    if any(line.split()[0] != "lo" for line in route.splitlines()[1:] if line.strip()):
        raise RuntimeError("A non-loopback IPv4 route is visible")
    if any(line.split()[-1] != "lo" for line in ipv6_route.splitlines() if line.strip()):
        raise RuntimeError("A non-loopback IPv6 route is visible")
    outcome = {}
    # TEST-NET-2 is a documentation-only address. The namespace must reject
    # this numeric-address connection immediately; DNS is never consulted.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        try:
            client.connect(("198.51.100.1", 443))
        except OSError as exc:
            outcome = {"errno": exc.errno, "error": str(exc), "target": ["198.51.100.1", 443]}
        else:
            raise RuntimeError("Network isolation failed: the test socket connected")
    if outcome.get("errno") != errno.ENETUNREACH:
        raise RuntimeError(f"Expected ENETUNREACH from the disconnected namespace, observed {outcome}")
    return {"namespace": namespace, "host_namespace": config["host_network_namespace"],
            "interfaces": interfaces, "ipv4_route_table": route, "ipv6_route_table": ipv6_route,
            "socket_attempt": outcome, "stage": stage}


def extract_archive(archive: Path, install: Path) -> dict:
    """Validate names ourselves, then retain tarfile's per-member link checks."""
    with tarfile.open(archive, "r:*") as bundle:
        members = bundle.getmembers()
        names = set()
        regular_bytes = 0
        for member in members:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or "\\" in member.name:
                raise RuntimeError(f"Unsafe archive member path: {member.name!r}")
            normalized = str(name)
            if normalized in names:
                raise RuntimeError(f"Duplicate archive member path: {member.name!r}")
            names.add(normalized)
            if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
                raise RuntimeError(f"Archive contains a special file: {member.name!r}")
            if member.issym() or member.islnk():
                link = PurePosixPath(member.linkname)
                if link.is_absolute() or "\\" in member.linkname:
                    raise RuntimeError(f"Unsafe archive link: {member.name!r} -> {member.linkname!r}")
                parent = install / name.parent if member.issym() else install
                if not (parent / member.linkname).resolve().is_relative_to(install):
                    raise RuntimeError(f"Archive link escapes installation: {member.name!r}")
            if member.isfile():
                regular_bytes += member.size
        # Unlike the default data filter alone, our preflight rejects leading
        # absolute paths rather than silently stripping their slash. The data
        # filter additionally resolves links at each actual extraction step.
        bundle.extractall(install, members=members, filter="data")
    return {"members": len(members), "regular_file_bytes": regular_bytes,
            "policy": "No absolute/traversal/duplicate member paths or special files; internal links only; tarfile data filter applied during extraction."}


def account_exec_trace(lines: list[str]) -> dict:
    """Retain exec attempts and pair PID-scoped unfinished/resumed syscalls.

    An ENOENT/EACCES attempt did not execute that program. Unknown or truncated
    outcomes remain errors; they must never be interpreted as failed attempts.
    """
    attempts, pending, errors, calls = [], {}, [], []
    quoted = r'"(?:[^"\\]|\\.)*"'

    def finish(attempt, body):
        syscall = attempt["syscall"]
        prefix = r'execve\(\s*' if syscall == "execve" else r'execveat\(\s*(?:AT_FDCWD|-?\d+(?:<[^>]*>)?)\s*,\s*'
        path = re.match(prefix + '(' + quoted + ')', body)
        if path is None or body[path.end():].lstrip().startswith("..."):
            errors.append({"pid": attempt["pid"], "reason": "Executable path is missing, truncated or unresolvable", "raw_lines": attempt["raw_lines"]})
        else:
            try:
                attempt["path"] = ast.literal_eval(path.group(1))
                if not isinstance(attempt["path"], str) or "\x00" in attempt["path"]:
                    raise ValueError("Invalid executable pathname")
            except (SyntaxError, ValueError) as exc:
                errors.append({"pid": attempt["pid"], "reason": str(exc), "raw_lines": attempt["raw_lines"]})
        # Match the final syscall result, not an '=' inside argv or a path.
        result = re.match(r'.*\)\s+=\s+(.*)$', body)
        if result is not None:
            attempt["result"] = result.group(1)
            if re.fullmatch(r'0(?:\s+<[^>]+>)?', attempt["result"]):
                attempt.update(outcome="succeeded", return_code=0)
            elif (failure := re.fullmatch(r'-1\s+([A-Z][A-Z0-9_]+)(?:\s+\(.*\))?', attempt["result"])):
                attempt.update(outcome="failed", return_code=-1, errno=failure.group(1),
                               errno_number=getattr(errno, failure.group(1), None))
        if attempt["outcome"] == "unresolved":
            errors.append({"pid": attempt["pid"], "reason": "Executable syscall outcome is unresolvable", "raw_lines": attempt["raw_lines"]})

    for number, line in enumerate(lines, 1):
        prefix = re.match(r'^(?:(\d+)\s+)?(.*)$', line)
        pid = int(prefix.group(1)) if prefix.group(1) is not None else None
        body = prefix.group(2)
        resumed = re.match(r'<\.\.\. (execve(?:at)?) resumed>(.*)', body)
        started = re.match(r'(execve(?:at)?)\(', body)
        if not started and not resumed:
            continue
        calls.append(line)
        if resumed:
            attempt = pending.pop(pid, None)
            if attempt is None or attempt["syscall"] != resumed.group(1):
                errors.append({"pid": pid, "reason": "Exec resume has no matching unfinished syscall", "raw_lines": [line]})
                continue
            attempt["raw_lines"].append(line)
            attempt["line_numbers"].append(number)
            finish(attempt, attempt.pop("unfinished_body") + resumed.group(2))
            continue
        attempt = {"pid": pid, "syscall": started.group(1), "path": None,
                   "outcome": "unresolved", "result": None, "return_code": None,
                   "errno": None, "errno_number": None, "line_numbers": [number], "raw_lines": [line]}
        attempts.append(attempt)
        if pid is None:
            errors.append({"pid": None, "reason": "Exec trace lacks a process ID", "raw_lines": [line]})
        if pid in pending:
            previous = pending.pop(pid)
            previous.pop("unfinished_body", None)
            errors.append({"pid": pid, "reason": "New exec before prior unfinished exec resolved", "raw_lines": previous["raw_lines"]})
        if "<unfinished ...>" in body:
            attempt["unfinished_body"] = body.split("<unfinished ...>", 1)[0]
            pending[pid] = attempt
        else:
            finish(attempt, body)
    for attempt in pending.values():
        attempt.pop("unfinished_body", None)
        errors.append({"pid": attempt["pid"], "reason": "Unfinished exec has no resumed outcome", "raw_lines": attempt["raw_lines"]})
    succeeded = [item for item in attempts if item["outcome"] == "succeeded"]
    failed = [item for item in attempts if item["outcome"] == "failed"]
    return {"exec_calls": calls, "exec_attempts": attempts, "exec_parse_errors": errors,
            "exec_paths": [item["path"] for item in succeeded],
            "successful_exec_paths": [item["path"] for item in succeeded],
            "attempted_exec_paths": [item["path"] for item in attempts],
            "failed_exec_attempts": failed}


def validate_exec_origins(record: dict, install: Path, executable: Path) -> None:
    """Allow only this release's pre-attested native executable to self-exec.

    A generic inside-install allowlist would also allow a helper script whose
    shebang invokes a host interpreter without a separate execve trace entry.
    This release needs no other executable; any future helper needs preflight.
    """
    attempts = record.get("exec_attempts", [])
    if record.get("exec_parse_errors") or not attempts:
        raise RuntimeError(f"{record['name']} has missing or unresolvable executable trace evidence")
    first = attempts[0]
    if first["outcome"] != "succeeded" or first["syscall"] != "execve" or first["path"] != str(executable):
        raise RuntimeError(f"{record['name']} lacks a successful initial exec of the native executable")
    violations = []
    for item in attempts:
        if item["outcome"] == "failed":
            continue
        if (item["outcome"] != "succeeded" or item["syscall"] != "execve" or
                not isinstance(item["path"], str) or not Path(item["path"]).is_absolute() or
                not Path(item["path"]).resolve().is_relative_to(install.resolve()) or
                item["path"] != str(executable)):
            violations.append(item)
    record["exec_origin_violations"] = violations
    record["allowed_successful_executable"] = str(executable)
    record["exec_origin_policy"] = ("All descendant exec attempts retained with PID/result/errno. Only successful absolute execve of the exact pre-attested native ELF is allowed for this release; failed attempts execute no program. All other successful targets, including inside-install helper scripts, execveat and unknown outcomes, fail closed. This is fixed-artifact verification, not hostile-runtime tamper attestation.")
    if violations:
        raise RuntimeError(f"{record['name']} successfully executed a program outside the extracted app runtime or its pre-attested native executable allowlist, or has an unresolvable executable origin")


def native_run(name: str, arguments: list[str], timeout: float, records: list[dict],
               environment_overrides: dict[str, str] | None = None) -> Path:
    artifacts = Path("/test/artifacts")
    stdout, stderr, trace = [artifacts / f"{name}.{suffix}" for suffix in ("stdout.log", "stderr.log", "strace.log")]
    # -f follows clone/fork/vfork descendants. Process syscalls and PID prefixes
    # make that coverage inspectable; -yy annotates socket/file descriptors.
    command = ["/usr/bin/strace", "-f", "-yy", "-s", "256", "-e", "trace=network,process,openat", "-o", str(trace), *arguments]
    record = {"name": name, "native_argv": arguments, "traced_argv": command, "timeout_seconds": timeout,
              "stdout": stdout.name, "stderr": stderr.name, "trace": trace.name}
    environment = dict(os.environ)
    if environment_overrides:
        if any(key not in {"DISPLAY", "QT_QPA_PLATFORM"} for key in environment_overrides):
            raise RuntimeError("Only isolated display settings may override the controlled command environment")
        environment.update(environment_overrides)
    record["environment_overrides"] = environment_overrides or {}
    records.append(record)
    started = time.monotonic()
    try:
        with stdout.open("w") as out, stderr.open("w") as error:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=error,
                                       env=environment, start_new_session=True)
            try:
                code = process.wait(timeout=timeout)
            except BaseException:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                raise
        record["exit_code"] = code
    except subprocess.TimeoutExpired:
        record["timed_out"] = True
        raise RuntimeError(f"{name} exceeded its bounded timeout; namespace exit will terminate remaining task processes")
    finally:
        record["wall_seconds"] = time.monotonic() - started
    trace_lines = trace.read_text(errors="replace").splitlines() if trace.exists() else []
    network_operation = r"socket|socketpair|bind|connect|listen|accept|accept4|sendto|recvfrom|sendmsg|recvmsg|sendmmsg|recvmmsg|shutdown|getsockname|getpeername|getsockopt|setsockopt"
    network_lines = [line for line in trace_lines if re.search(rf"^(?:\d+\s+)?(?:(?:{network_operation})\(|<\.\.\. (?:{network_operation}) resumed>)", line)]
    record["ip_network_calls"] = [line for line in network_lines if "AF_INET" in line or re.search(r"<(?:TCP|UDP|UDPLITE|SCTP)(?:v6)?:", line)]
    record["unix_network_calls"] = [line for line in network_lines if "AF_UNIX" in line]
    record.update(account_exec_trace(trace_lines))
    record["process_creation_calls"] = [line for line in trace_lines if re.search(r"\b(?:clone3?|fork|vfork)\(", line)]
    record["observed_trace_pids"] = sorted({int(match.group(1)) for line in trace_lines if (match := re.match(r"^(\d+)\s", line))})
    record["model_artifact_open_calls"] = [line for line in trace_lines if "openat(" in line and any(suffix in line for suffix in (".onnx\"", ".data\""))]
    record["successful_file_opens"] = sorted({match.group(1) for line in trace_lines
                                              if "openat" in line and (match := re.search(r"= \d+<(/[^>]+)>", line))})
    record["trace_sha256"] = sha256(trace) if trace.is_file() else None
    record["trace_policy"] = "strace -f follows all descendants; process calls and PID prefixes retained. Reject every IPv4/IPv6 socket syscall, including socket creation before connect/send. UNIX/local netlink activity retained separately."
    if not record["exec_calls"] or not record["observed_trace_pids"]:
        raise RuntimeError(f"{name} lacks a trace of the native executable and its process IDs")
    if code != 0:
        raise RuntimeError(f"{name} failed with exit {code}; inspect {stderr.name}")
    if record["ip_network_calls"]:
        raise RuntimeError(f"{name} made an IPv4/IPv6 socket call despite requiring no network; exact denied calls are retained")
    return stdout


def wait_for_xvfb_display(read_fd: int, process: subprocess.Popen, timeout: float = 15,
                          socket_directory: Path = Path("/tmp/.X11-unix")) -> tuple[str, Path]:
    """Read the complete displayfd line, then verify its local listener.

    Xvfb writes the display digits and newline separately. A readable pipe
    therefore does not yet mean its complete startup notification arrived.
    The caller owns the pipe and keeps it open until the server is reaped.
    """
    deadline = time.monotonic() + timeout
    payload = bytearray()
    while b"\n" not in payload:
        code = process.poll()
        if code is not None:
            raise RuntimeError(f"Isolated Xvfb exited with status {code} before display readiness")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Isolated Xvfb did not return a complete display line within {timeout:g} seconds")
        if not select.select([read_fd], [], [], min(remaining, 0.1))[0]:
            continue
        chunk = os.read(read_fd, 64)
        if not chunk:
            raise RuntimeError(f"Isolated Xvfb closed displayfd before a complete display line: {bytes(payload)!r}")
        payload.extend(chunk)
        if len(payload) > 64:
            raise RuntimeError("Isolated Xvfb returned an overlong display line")
    number, _, trailing = bytes(payload).partition(b"\n")
    if not number.isdigit() or trailing:
        raise RuntimeError(f"Isolated Xvfb returned an invalid display line: {bytes(payload)!r}")
    display = number.decode("ascii")
    socket_path = socket_directory / f"X{display}"
    last_error = None
    while True:
        code = process.poll()
        if code is not None:
            raise RuntimeError(f"Isolated Xvfb exited with status {code} before its UNIX display was ready")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Isolated Xvfb UNIX display was not ready within {timeout:g} seconds: {last_error}")
        if socket_path.is_socket():
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(min(remaining, 0.2))
                    probe.connect(str(socket_path))
                if process.poll() is not None:
                    raise RuntimeError("Isolated Xvfb exited during its UNIX display readiness probe")
                return display, socket_path
            except OSError as exc:
                last_error = str(exc)
        time.sleep(min(remaining, 0.02))


def x11_desktop_smoke(executable: Path, arguments: list[str], timeout: float,
                      result: dict) -> None:
    """Own an isolated OS display server; keep only application calls in its trace."""
    artifacts = Path("/test/artifacts")
    display_server = Path("/usr/bin/Xvfb")
    read_fd, write_fd = os.pipe2(os.O_CLOEXEC)
    command = [str(display_server), "-displayfd", str(write_fd), "-screen", "0", "1280x900x24",
               "-nolisten", "tcp", "-noreset", "-ac"]
    helper = {"role": "Test-control-only X11 display facility, not application runtime",
              "argv": command, "executable_sha256": sha256(display_server),
              "scope": "Fresh namespace /tmp and network namespace; TCP listening disabled; no shared display or user session.",
              "started_at_utc": datetime.now(timezone.utc).isoformat(), "reaped": False}
    result["x11_test_control"] = helper
    process = None
    started = time.monotonic()
    try:
        with (artifacts / "xvfb.stdout.log").open("w") as out, (artifacts / "xvfb.stderr.log").open("w") as error:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=error,
                                       env=dict(os.environ), pass_fds=(write_fd,), start_new_session=True)
            helper["pid"] = process.pid
            os.close(write_fd)
            write_fd = -1
            display, socket_path = wait_for_xvfb_display(read_fd, process)
            helper.update(display=f":{display}", unix_socket=str(socket_path), ready_seconds=time.monotonic() - started,
                          readiness="Complete newline-terminated displayfd number and successful local UNIX socket connection")
            native_run("desktop-smoke", [str(executable), *arguments], timeout, result["commands"],
                       {"DISPLAY": f":{display}", "QT_QPA_PLATFORM": "xcb"})
            record = result["commands"][-1]
            app_directory = executable.parent.resolve()
            plugin = [path for path in record["successful_file_opens"]
                      if Path(path).name == "libqxcb.so" and Path(path).resolve().is_relative_to(app_directory)]
            cursor = [path for path in record["successful_file_opens"]
                      if "libxcb-cursor" in Path(path).name and Path(path).resolve().is_relative_to(app_directory)]
            if not plugin or not cursor:
                raise RuntimeError("The X11 app did not trace successful reads of its bundled XCB platform and cursor libraries")
            if not any(str(socket_path) in line and "connect(" in line for line in record["unix_network_calls"]):
                raise RuntimeError("The application trace did not connect to the owned X11 UNIX socket")
            if process.poll() is not None:
                raise RuntimeError("The owned X11 display server exited during the desktop smoke")
            helper.update(bundled_xcb_plugin=plugin, bundled_cursor_libraries=cursor,
                          application_connected_to_owned_unix_socket=True, status="passed")
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
            try:
                helper["exit_code"] = process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                helper["exit_code"] = process.wait(timeout=10)
            helper["reaped"] = True
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)
        helper["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        helper["wall_seconds"] = time.monotonic() - started


def bundled_packs(resource_root: Path, doctor: dict) -> dict:
    packs = {}
    for family, scale, relative in MODEL_PACKS:
        directory = resource_root / "models" / relative
        manifest_path = directory / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        if manifest.get("scale") != scale:
            raise RuntimeError(f"Bundled {family} {scale}x pack declares a different native scale")
        artifacts = []
        for artifact in manifest.get("artifacts", []):
            filename = artifact["filename"]
            if Path(filename).name != filename or filename in {"", ".", ".."} or "\\" in filename:
                raise RuntimeError("Bundled model manifest contains an unsafe artifact name")
            path = directory / filename
            if path.is_symlink() or not path.is_file() or path.stat().st_size != artifact["bytes"] or sha256(path) != artifact["sha256"]:
                raise RuntimeError(f"Bundled model artifact checksum/size mismatch: {path}")
            artifacts.append({**artifact, "path": str(path.resolve())})
        if not artifacts or manifest.get("model_filename") not in {item["filename"] for item in artifacts}:
            raise RuntimeError("Bundled model manifest has no verified inference graph")
        packs[f"{family}-{scale}x"] = {"family": family, "native_scale": scale, "id": manifest["id"],
                                      "manifest": str(manifest_path), "manifest_sha256": sha256(manifest_path),
                                      "artifacts": artifacts}
    if {pack["id"] for pack in packs.values()} != {item["id"] for item in doctor.get("models", [])}:
        raise RuntimeError("Doctor's verified models differ from the three bundled packs")
    return packs


def validate_export(path: Path, source: Path, expected: dict, pack: dict,
                    command: dict, *, scale: int = 2,
                    preset: str = "Preserve Detail", preview_seconds: float | None = None) -> dict:
    receipt_path = Path(str(path) + ".receipt.json")
    receipt = json.loads(receipt_path.read_text())
    validation = receipt.get("validation", {})
    if not all(validation.get(key) is True for key in ("decoded", "timing_preserved", "audio_bitstream_preserved", "color_metadata_matches_resolved_settings")):
        raise RuntimeError(f"Export receipt does not verify decoding, timing, audio and color: {receipt_path}")
    if receipt.get("source_sha256") != sha256(source) or receipt.get("output_sha256") != sha256(path):
        raise RuntimeError(f"Export receipt hashes do not match actual source/output bytes: {path}")
    if receipt.get("original_unchanged") is not True:
        raise RuntimeError(f"Export did not verify the original remained unchanged: {path}")
    if (receipt.get("width"), receipt.get("height")) != (expected["width"] * scale, expected["height"] * scale):
        raise RuntimeError(f"Export raster does not match the frozen input at {scale}x: {path}")
    settings = receipt.get("settings", {})
    if settings.get("scale") != scale or settings.get("preset") != preset or settings.get("provider") != "cpu":
        raise RuntimeError(f"Export settings differ from the requested offline CPU test: {path}")
    model = receipt.get("model", {})
    expected_artifacts = [{key: item[key] for key in ("filename", "sha256", "bytes")} for item in pack["artifacts"]]
    if (model.get("id") != pack["id"] or model.get("native_scale") != pack["native_scale"] or
            model.get("artifacts") != expected_artifacts or model.get("providers") != ["CPUExecutionProvider"]):
        raise RuntimeError(f"Export did not execute the requested checksummed bundled CPU model: {path}")
    for artifact in pack["artifacts"]:
        if not any(artifact["path"] in line for line in command["model_artifact_open_calls"]):
            raise RuntimeError(f"No traced model artifact read for this inference command: {artifact['path']}")
    if len(validation.get("audio", [])) != expected["audio_tracks"]:
        raise RuntimeError(f"Export audio-track count differs from the frozen input: {path}")
    if Fraction(validation.get("sample_aspect_ratio", "0")) != Fraction(expected["sample_aspect_ratio"].replace(":", "/")):
        raise RuntimeError(f"Export pixel aspect ratio differs from the frozen input: {path}")
    if preview_seconds is not None:
        first = Fraction(expected["timeline"]["first"])
        expected_times = [Fraction(value) for value in expected["presentation_times"] if Fraction(value) < first + Fraction(str(preview_seconds))]
        if receipt.get("preview_seconds") != preview_seconds or receipt.get("frames") != len(expected_times) or not expected_times:
            raise RuntimeError(f"The requested bounded preview has a different frame count: {path}")
        timeline = validation.get("video_timeline", {})
        if Fraction(timeline.get("first", "-1")) != expected_times[0] or Fraction(timeline.get("last", "-1")) != expected_times[-1]:
            raise RuntimeError(f"Preview presentation timestamps do not match the frozen source: {path}")
    else:
        if receipt.get("preview_seconds") is not None or receipt.get("frames") != expected["frames"]:
            raise RuntimeError(f"Full export is truncated or has a different frame count: {path}")
        actual_timeline = validation.get("video_timeline", {})
        if any(Fraction(actual_timeline.get(key, "-1")) != Fraction(expected["timeline"][key]) for key in ("first", "last", "end")):
            raise RuntimeError(f"Full export endpoints differ from the frozen presentation timeline: {path}")
    return {"output": path.name, "sha256": sha256(path), "bytes": path.stat().st_size,
            "receipt": receipt_path.name, "source_sha256": sha256(source), "validation": validation,
            "model": model, "requested_scale": scale, "preview_seconds": preview_seconds,
            "frames": receipt["frames"], "native_inference_and_artifact_reads_verified": True}


def inside() -> int:
    """Executed only by isolated system Python inside bwrap; no site imports."""
    config = json.loads(Path("/test/config.json").read_text())
    artifacts = Path("/test/artifacts")
    artifacts.mkdir()
    result = {"status": "running", "started_at_utc": datetime.now(timezone.utc).isoformat(),
              "artifact_sha256": config["artifact_sha256"], "commands": [], "exports": [],
              "scope": "Linux CPU clean offline extraction/launch/preview/export and real X11/XCB desktop smoke on an owned isolated Xvfb. No native Mac or Topaz test."}
    try:
        result["network"] = network_proof(config, "before archive extraction")
        result["profile"] = {"unchanged_home_path": os.environ["HOME"], "initial_entries": [p.name for p in Path.home().iterdir()]}
        if result["profile"]["initial_entries"]:
            raise RuntimeError("The namespace profile is not empty")
        result["hidden_developer_paths"] = {path: Path(path).exists() for path in config["hidden_paths"]}
        if any(result["hidden_developer_paths"].values()):
            raise RuntimeError("A developer checkout, environment or fixture source leaked into the clean namespace")
        result["masked_host_roots"] = {path: [item.name for item in Path(path).iterdir()] for path in config["masked_host_roots"]}
        if any(result["masked_host_roots"].values()):
            raise RuntimeError("A host runtime, alternate home, cache or mounted worktree leaked into a masked root")
        result["read_only_os_roots"] = config["read_only_os_roots"]
        result["bundle_entries"] = [item.name for item in Path("/bundle").iterdir()]
        if result["bundle_entries"] != [config["archive_name"]]:
            raise RuntimeError("The archive mount exposes unrelated host files")
        result["controlled_environment"] = dict(os.environ)
        if dict(os.environ) != config["controlled_environment"]:
            raise RuntimeError("Unexpected inherited environment variables reached the clean namespace")
        result["orchestrator"] = {"executable": sys.executable, "isolated": bool(sys.flags.isolated),
                                  "no_site": bool(sys.flags.no_site), "sys_path": sys.path,
                                  "developer_modules_visible": {name: importlib.util.find_spec(name) is not None for name in ("PySide6", "av", "onnxruntime")}}
        if any(result["orchestrator"]["developer_modules_visible"].values()):
            raise RuntimeError("Developer application dependencies are visible to the system-Python orchestrator")
        runtime_dir = Path(os.environ["XDG_RUNTIME_DIR"])
        runtime_dir.mkdir(mode=0o700)
        archive = Path("/bundle") / config["archive_name"]
        if sha256(archive) != config["artifact_sha256"]:
            raise RuntimeError("Archive bytes changed after host preflight")
        install = Path("/test/install")
        install.mkdir()
        extraction_started = time.monotonic()
        result["archive_extraction"] = extract_archive(archive, install)
        result["offline_extraction_seconds"] = time.monotonic() - extraction_started
        executable = (install / config["relative_executable"]).resolve()
        if not executable.is_relative_to(install) or not executable.is_file() or not os.access(executable, os.X_OK):
            raise RuntimeError("The archive does not contain the expected executable with executable permissions")
        with executable.open("rb") as handle:
            if handle.read(4) != b"\x7fELF":
                raise RuntimeError("Expected a native Linux ELF application, not a script/developer Python launcher")
        result["native_executable"] = {"path": str(executable), "sha256": sha256(executable), "bytes": executable.stat().st_size}
        doctor_stdout = native_run("doctor", [str(executable), "--doctor"], min(config["timeout"], 180), result["commands"])
        doctor = json.loads(doctor_stdout.read_text())
        runtime = doctor.get("runtime", {})
        if doctor.get("status") != "verified" or runtime.get("frozen") is not True:
            raise RuntimeError("Doctor did not confirm a verified frozen application/runtime")
        for key in ("executable", "prefix", "av_file", "onnxruntime_file"):
            if not runtime.get(key) or not Path(runtime[key]).resolve().is_relative_to(install):
                raise RuntimeError(f"Doctor runtime field {key} does not resolve within the extracted app")
        if not Path(doctor["resource_root"]).resolve().is_relative_to(install):
            raise RuntimeError("The offline model/resource directory is outside the extracted app")
        result["doctor"] = doctor
        packs = bundled_packs(Path(doctor["resource_root"]).resolve(), doctor)
        result["bundled_packs"] = packs
        outputs = artifacts / "exports"
        outputs.mkdir()
        source = Path("/test/inputs") / config["fixtures"][0]["name"]
        preview = outputs / f"{source.stem}-preview.mp4"
        common = ["--scale", "2", "--model", "nomos", "--provider", "cpu", "--threads", "2"]
        native_run("preview", [str(executable), "--headless", str(source), "--output", str(preview),
                               *common, "--preset", "Clean Compression", "--preview-seconds", "2"], config["timeout"], result["commands"])
        result["exports"].append(validate_export(preview, source, config["fixtures"][0]["expected"], packs["nomos-2x"],
                                                  result["commands"][-1], preset="Clean Compression", preview_seconds=2.0))
        for fixture in config["fixtures"]:
            source = Path("/test/inputs") / fixture["name"]
            output = outputs / f"{source.stem}-full.mp4"
            native_run(f"export-{source.stem}", [str(executable), "--headless", str(source), "--output", str(output),
                       *common, "--preset", "Preserve Detail"], config["timeout"], result["commands"])
            result["exports"].append(validate_export(output, source, fixture["expected"], packs["nomos-2x"], result["commands"][-1]))
        # Every bundled graph must actually infer, rather than merely pass a
        # checksum doctor. One frame is enough for a clean-install model smoke;
        # full-fixture quality/runtime benchmarking remains a separate result.
        small = min(config["fixtures"], key=lambda item: item["expected"]["width"] * item["expected"]["height"])
        source = Path("/test/inputs") / small["name"]
        for family in ("nomos", "realesrgan"):
            name = f"model-smoke-{family}-4x"
            output = outputs / f"{source.stem}-{name}.mp4"
            native_run(name, [str(executable), "--headless", str(source), "--output", str(output),
                       "--model", family, "--scale", "4", "--provider", "cpu", "--threads", "2",
                       "--preset", "Preserve Detail", "--preview-seconds", "0.02"], config["timeout"], result["commands"])
            result["exports"].append(validate_export(output, source, small["expected"], packs[f"{family}-4x"],
                                                      result["commands"][-1], scale=4, preview_seconds=0.02))
        result["executed_model_ids"] = sorted({item["model"]["id"] for item in result["exports"]})
        if set(result["executed_model_ids"]) != {item["id"] for item in packs.values()}:
            raise RuntimeError("Not every bundled model executed real inference")
        # Display a real completed export in the app. This smoke entry point
        # seeds UI state only; the preceding native inference produced the file.
        ui_source = Path("/test/inputs") / config["fixtures"][-1]["name"]
        ui_output = outputs / f"{ui_source.stem}-full.mp4"
        screenshot = artifacts / "offline-desktop.png"
        x11_desktop_smoke(executable, [str(ui_source), "--ui-smoke-output", str(ui_output),
                          "--ui-smoke-screenshot", str(screenshot)], min(config["timeout"], 90), result)
        with screenshot.open("rb") as handle:
            if handle.read(8) != b"\x89PNG\r\n\x1a\n":
                raise RuntimeError("Desktop smoke did not save a PNG screenshot")
        result["screenshot"] = {"path": screenshot.name, "bytes": screenshot.stat().st_size, "sha256": sha256(screenshot), "visual_inspection": "required after this script; PNG existence alone is not visual quality proof"}
        for fixture in config["fixtures"]:
            if sha256(Path("/test/inputs") / fixture["name"]) != fixture["sha256"]:
                raise RuntimeError("A copied frozen input changed during the offline test")
        result["network_after"] = network_proof(config, "after all application commands")
        for command in result["commands"]:
            validate_exec_origins(command, install, Path(command["native_argv"][0]))
        result["app_ip_network_calls"] = sum(len(command["ip_network_calls"]) for command in result["commands"])
        if result["app_ip_network_calls"] != 0:
            raise RuntimeError("One or more application commands made an IP socket syscall")
        result["status"] = "passed"
    except BaseException as exc:
        result.update(status="failed", error=str(exc), error_type=type(exc).__name__, traceback=traceback.format_exc())
    finally:
        result["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        write_json(artifacts / "offline-install-receipt.json", result)
    return 0 if result["status"] == "passed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True, help="Final built Linux .tar.gz/.tar.xz artifact")
    parser.add_argument("--artifact-sha256", help="Optional independently recorded expected archive checksum")
    parser.add_argument("--fixtures", type=Path, default=ROOT.parent / "fixtures/frozen")
    parser.add_argument("--fixture-lock", type=Path, help="Default: fixture-lock.json beside the frozen directory")
    parser.add_argument("--fixture", action="append", help="Frozen filename; repeat to select. Default: all three fixed clips")
    parser.add_argument("--executable", default="MagicUpscale/MagicUpscale", help="Archive-relative native executable")
    parser.add_argument("--results", type=Path, default=ROOT.parent / "evidence/offline-install")
    parser.add_argument("--timeout", type=float, default=1200, help="Per-inference timeout in seconds")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("This harness verifies a Linux artifact only")
    artifact = args.artifact.resolve(strict=True)
    fixture_dir = args.fixtures.resolve(strict=True)
    if not artifact.is_file() or not tarfile.is_tarfile(artifact):
        parser.error("--artifact must name an existing final tar archive")
    if not 1 <= args.timeout <= 7200:
        parser.error("--timeout must be between 1 and 7200 seconds")
    relative_executable = Path(args.executable)
    if relative_executable.is_absolute() or ".." in relative_executable.parts:
        parser.error("--executable must stay within the archive")
    for tool in ("bwrap", "strace", "Xvfb"):
        if shutil.which(tool, path="/usr/bin:/bin") is None:
            parser.error(f"Existing {tool} is required; this harness does not install tools")
    archive_hash = sha256(artifact)
    if args.artifact_sha256 and args.artifact_sha256 != archive_hash:
        parser.error("Archive checksum differs from --artifact-sha256")
    names = args.fixture or DEFAULT_NAMES
    if any(Path(name).name != name for name in names) or len(set(names)) != len(names):
        parser.error("Select distinct plain frozen filenames")
    lock_path = (args.fixture_lock or fixture_dir.parent / "fixture-lock.json").resolve(strict=True)
    lock = json.loads(lock_path.read_text())
    locked = {Path(item["path"]).name: item for item in lock["fixtures"]}
    inputs = []
    for name in names:
        path = fixture_dir / name
        if not path.is_file() or path.is_symlink():
            parser.error(f"Frozen fixture is missing or is a symlink: {path}")
        actual_hash = sha256(path)
        entry = locked.get(name)
        if entry is None or entry["sha256"] != actual_hash:
            parser.error(f"Input does not match the frozen fixture lock: {name}")
        streams = entry["metadata"]["streams"]
        video = next(stream for stream in streams if stream["codec_type"] == "video")
        frames = [frame for frame in entry["metadata"]["presentation_frames"] if frame.get("media_type") == "video"]
        time_base = Fraction(video["time_base"])
        expected = {"width": video["width"], "height": video["height"], "frames": len(frames),
                    "audio_tracks": sum(stream["codec_type"] == "audio" for stream in streams),
                    "sample_aspect_ratio": video.get("sample_aspect_ratio", "1:1"),
                    "presentation_times": [str(frame["best_effort_timestamp"] * time_base) for frame in frames],
                    "timeline": {"first": str(frames[0]["best_effort_timestamp"] * time_base),
                                 "last": str(frames[-1]["best_effort_timestamp"] * time_base),
                                 # ffprobe's B-frame pkt_duration can refer to
                                 # decode order and differ by a microsecond.
                                 # The frozen video track endpoint is canonical.
                                 "end": str((video.get("start_pts", frames[0]["best_effort_timestamp"]) + video["duration_ts"]) * time_base)}}
        inputs.append({"name": name, "sha256": actual_hash, "bytes": path.stat().st_size, "expected": expected})
    environment = clean_environment()
    results = args.results.resolve()
    results.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + "-" + archive_hash[:12]
    retained = results / run_id
    retained.mkdir()
    receipt = {"status": "running", "artifact": str(artifact), "artifact_sha256": archive_hash,
               "fixture_lock": str(lock_path), "fixture_lock_sha256": sha256(lock_path),
               "fixtures": inputs, "started_at_utc": datetime.now(timezone.utc).isoformat(),
               "script_sha256": sha256(Path(__file__)), "results": str(retained)}
    write_json(retained / "host-receipt.json", receipt)
    workspace = None
    try:
        with tempfile.TemporaryDirectory(prefix="magic-upscale-offline-", dir=results) as temporary:
            workspace = Path(temporary)
            (workspace / "inputs").mkdir()
            for fixture in inputs:
                shutil.copyfile(fixture_dir / fixture["name"], workspace / "inputs" / fixture["name"])
            shutil.copyfile(Path(__file__), workspace / "control.py")
            config = {"archive_name": artifact.name, "artifact_sha256": archive_hash,
                      "relative_executable": str(relative_executable), "fixtures": inputs, "timeout": args.timeout,
                      "host_network_namespace": os.readlink("/proc/self/ns/net"),
                      "hidden_paths": [str(ROOT), str(ROOT / ".venv"), str(ROOT / "models"), str(fixture_dir)],
                      "masked_host_roots": MASKED_HOST_ROOTS,
                      "read_only_os_roots": [path for path in READ_ONLY_OS_ROOTS if Path(path).exists()],
                      "controlled_environment": environment}
            write_json(workspace / "config.json", config)
            command = namespace_prefix(environment)
            # Bind the exact archive, not its parent, which might also contain
            # source, developer dependencies, caches or prior output artifacts.
            command.extend(["--dir", "/bundle", "--ro-bind", str(artifact), f"/bundle/{artifact.name}",
                       "--bind", str(workspace), "/test",
                       "--ro-bind", str(workspace / "inputs"), "/test/inputs", "--chdir", "/test",
                       "/usr/bin/python3", "-I", "-S", "/test/control.py", "--inside"])
            receipt["namespace_argv"] = command
            receipt["controlled_environment"] = environment
            write_json(retained / "host-receipt.json", receipt)
            # This long, bounded command may be run by the owning chat's
            # transient systemd unit. The harness creates no schedules/services.
            with (retained / "namespace.stdout.log").open("w") as stdout, (retained / "namespace.stderr.log").open("w") as stderr:
                process = subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL,
                                           stdout=stdout, stderr=stderr, start_new_session=True)
                receipt["namespace_process"] = {"pid": process.pid, "reaped": False}
                try:
                    code = process.wait(timeout=args.timeout * (len(inputs) + 3) + 360)
                except BaseException:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    raise
                finally:
                    receipt["namespace_process"].update(reaped=process.returncode is not None,
                                                        exit_code=process.returncode)
            receipt["namespace_exit_code"] = code
            artifacts = workspace / "artifacts"
            if artifacts.exists():
                shutil.copytree(artifacts, retained / "artifacts", ignore=shutil.ignore_patterns(".*.partial-*", "*.tmp"))
            child_receipt = retained / "artifacts/offline-install-receipt.json"
            if not child_receipt.is_file():
                raise RuntimeError("Namespace did not produce a receipt; inspect namespace.stderr.log")
            child = json.loads(child_receipt.read_text())
            if code != 0 or child.get("status") != "passed":
                raise RuntimeError(child.get("error", f"Namespace failed with exit {code}"))
            receipt["status"] = "passed"
            receipt["visual_inspection"] = "Pending human/agent view_image inspection of artifacts/offline-desktop.png"
        if any(sha256(fixture_dir / item["name"]) != item["sha256"] for item in inputs):
            raise RuntimeError("Original frozen inputs changed outside the isolated test")
    except BaseException as exc:
        receipt.update(status="failed", error=str(exc), error_type=type(exc).__name__)
    finally:
        # This runs after TemporaryDirectory.__exit__ even when child validation
        # raises. Check the actual root, rather than reporting a planned cleanup.
        if workspace is not None:
            exists = os.path.lexists(workspace)
            receipt["temporary_cleanup"] = {"workspace": str(workspace), "root_exists_after_context_exit": exists,
                                             "checked_at_utc": datetime.now(timezone.utc).isoformat()}
            receipt["temporary_install_and_profile_removed"] = not exists and receipt.get("namespace_process", {}).get("reaped", True)
            if not receipt["temporary_install_and_profile_removed"]:
                receipt["status"] = "failed"
                receipt["cleanup_error"] = "Temporary workspace still exists or the namespace process was not reaped"
        receipt["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        write_json(retained / "host-receipt.json", receipt)
    print(json.dumps({"status": receipt["status"], "receipt": str(retained / "host-receipt.json"), "error": receipt.get("error")}, indent=2))
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(inside() if sys.argv[1:] == ["--inside"] else main())

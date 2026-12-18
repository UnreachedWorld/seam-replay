"""Replay two saved JSON exchanges through one trusted, offline consumer check."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import ModuleType


DRIVER_TIMEOUT_SECONDS = 30
WORKER_POLL_SECONDS = 0.01


class InvalidExchange(ValueError):
    """The supplied JSON or its capture metadata could not be read."""


class OfflineReplayBlocked(RuntimeError):
    """A driver attempted to open a network path or launch another program."""


class InvalidEffect(ValueError):
    """The driver could not return a Boolean downstream effect."""


def revision(value):
    """Recognize full hexadecimal Git revisions without echoing invalid input."""
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value) is not None


def unique_object(items):
    """Refuse duplicate JSON fields so one value cannot hide another."""
    result = {}
    for key, value in items:
        if key in result:
            raise InvalidExchange
        result[key] = value
    return result


def invalid_number(_name):
    """Reject non-JSON numeric values accepted by Python's decoder by default."""
    raise InvalidExchange


def load_exchange(path):
    """Read a saved payload and keep only the three public producer metadata fields."""
    try:
        exchange = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object,
                              parse_constant=invalid_number)
        producer = exchange["producer"]
        saved_revision = producer["revision"]
        version = producer["version"]
        captured_at = producer["captured_at"]
        payload = exchange["payload"]
        if not revision(saved_revision) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]*", version):
            raise InvalidExchange
        utc = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z"
        if not re.fullmatch(utc, captured_at):
            raise InvalidExchange
        datetime.fromisoformat(captured_at)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise InvalidExchange("invalid exchange or producer metadata") from None
    return {"revision": saved_revision, "version": version, "captured_at": captured_at}, payload


def pointer_child(path, name):
    """Append one child using JSON Pointer escaping."""
    return path + "/" + name.replace("~", "~0").replace("/", "~1")


def first_difference(control, captured, path=""):
    """Find the first changed JSON field using sorted object keys and array order."""
    if type(control) is not type(captured):
        return path
    if isinstance(control, dict):
        for name in sorted(control.keys() | captured.keys()):
            child = pointer_child(path, name)
            if name not in control or name not in captured:
                return child
            changed = first_difference(control[name], captured[name], child)
            if changed is not None:
                return changed
    elif isinstance(control, list):
        for position, (left, right) in enumerate(zip(control, captured)):
            changed = first_difference(left, right, pointer_child(path, str(position)))
            if changed is not None:
                return changed
        if len(control) != len(captured):
            return pointer_child(path, str(min(len(control), len(captured))))
    elif control != captured:
        return path
    return None


def offline_audit(event, _arguments):
    """Prevent a trusted Python driver from accidentally using sockets or child programs."""
    external = ("socket.", "subprocess.", "os.exec", "os.fork", "os.posix_spawn", "os.spawn", "os.startfile",
                "os.system", "ctypes.")
    if event.startswith(external):
        raise OfflineReplayBlocked("offline replay blocked a driver operation")


def block_native_process(*_args, **_kwargs):
    """Refuse the same native process entry point used by the POSIX subprocess wrapper."""
    raise OfflineReplayBlocked("offline replay blocked a driver operation")


def worker(path):
    """Evaluate one exchange in a fresh worker with the accidental-call guards installed."""
    sys.addaudithook(offline_audit)
    try:
        import _posixsubprocess

        _posixsubprocess.fork_exec = block_native_process
        subprocess._fork_exec = block_native_process
        request = json.load(sys.stdin)
        driver = ModuleType("_seam_replay_driver")
        driver.__file__ = str(path)
        # Register the module before executing the snapshot so postponed annotations resolve.
        sys.modules[driver.__name__] = driver
        exec(compile(request["driver"], str(path), "exec"), vars(driver))
        observed = driver.effect(request["payload"])
        if type(observed) is bool:
            return 0 if observed else 1
    except OfflineReplayBlocked:
        return 3
    except (Exception, SystemExit):
        return 2
    return 2


def driver_source(path):
    """Read the trusted Python driver once so both invocations use identical source."""
    try:
        resolved = path.resolve()
        if path.suffix == ".py" and resolved.is_file():
            return resolved, resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeError, RuntimeError):
        pass
    raise InvalidEffect("the driver could not be read as a UTF-8 Python file")


def worker_cleanup_support():
    """Require a non-reaping wait and a process-list command before starting a worker."""
    ps = shutil.which("ps")
    required = ("waitid", "P_PID", "WEXITED", "WNOHANG", "WNOWAIT", "killpg")
    if os.name != "posix" or not all(hasattr(os, name) for name in required) or ps is None:
        raise InvalidEffect("safe worker cleanup needs POSIX waitid with WNOWAIT and ps")
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
    try:
        # The calling process is not its own child. ECHILD confirms the flags were accepted.
        os.waitid(os.P_PID, os.getpid(), flags)
    except ChildProcessError:
        return flags, ps
    except OSError:
        raise InvalidEffect("safe worker cleanup needs POSIX waitid with WNOWAIT and ps") from None
    raise InvalidEffect("safe worker cleanup could not confirm non-reaping wait support")


def observe_worker_exit(pid, flags):
    """Wait up to the driver deadline without releasing the worker's process ID."""
    deadline = time.monotonic() + DRIVER_TIMEOUT_SECONDS
    while True:
        try:
            status = os.waitid(os.P_PID, pid, flags)
        except OSError:
            raise InvalidEffect("safe worker cleanup could not confirm worker ownership") from None
        if status is not None:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(WORKER_POLL_SECONDS, remaining))


def worker_group_has_children(ps, group_id):
    """Check for live group members other than the still-owned worker leader."""
    listing = subprocess.run([ps, "-e", "-o", "pid=", "-o", "pgid=", "-o", "stat="], text=True,
                             capture_output=True, timeout=DRIVER_TIMEOUT_SECONDS, check=True)
    for line in listing.stdout.splitlines():
        pid, group, state = line.split()
        if int(group) == group_id and int(pid) != group_id and not state.startswith("Z"):
            return True
    return False


def stop_worker_group(group_id):
    """Stop the disposable group while the parent still owns its leader's ID."""
    try:
        os.killpg(group_id, signal.SIGKILL)
    except ProcessLookupError:
        pass


def finish_worker(worker, flags):
    """Stop and reap only a worker the parent still owns, even after an interruption."""
    try:
        os.waitid(os.P_PID, worker.pid, flags)
    except OSError:
        raise InvalidEffect("safe worker cleanup could not confirm worker ownership") from None
    try:
        stop_worker_group(worker.pid)
    finally:
        worker.wait()


def run_driver(path, source, payload):
    """Discard driver output and reap the worker only after group cleanup."""
    flags, ps = worker_cleanup_support()
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--_worker", str(path)]
    try:
        request = json.dumps({"driver": source, "payload": payload}, allow_nan=False).encode()
        # An anonymous file avoids a pipe write blocking the deadline or communicate reaping the worker.
        with tempfile.TemporaryFile() as input_file:
            input_file.write(request)
            input_file.seek(0)
            worker = None
            try:
                worker = subprocess.Popen(command, stdin=input_file, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, start_new_session=True)
                exited = observe_worker_exit(worker.pid, flags)
                remaining = exited and worker_group_has_children(ps, worker.pid)
            finally:
                if worker is not None:
                    finish_worker(worker, flags)
    except InvalidEffect:
        raise
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        raise InvalidEffect("the driver could not report a Boolean effect") from None
    if not exited:
        raise InvalidEffect("the driver timed out and its worker group was stopped")
    if remaining:
        raise InvalidEffect("the driver left a child process and its worker group was stopped")
    if worker.returncode == 3:
        raise OfflineReplayBlocked("offline replay blocked a driver operation")
    if worker.returncode in (0, 1):
        return worker.returncode == 0
    raise InvalidEffect("the driver could not report a Boolean effect")


def main():
    """Read two exchanges and emit one receipt without displaying either payload."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("control", type=Path, help="saved exchange known to produce the expected effect")
    parser.add_argument("captured", type=Path, help="saved exchange to compare with the control")
    parser.add_argument("--consumer-revision", required=True, help="exact revision of the consumer under test")
    parser.add_argument("--driver", required=True, type=Path, help="trusted local Python file defining effect(payload)")
    parser.add_argument("--show-field", action="append", default=[], help="JSON Pointer approved for receipt output")
    args = parser.parse_args()
    try:
        if not revision(args.consumer_revision):
            raise InvalidExchange("the consumer revision must be a full lowercase Git hash")
        control_source, control = load_exchange(args.control)
        captured_source, captured = load_exchange(args.captured)
        try:
            changed = first_difference(control, captured)
        except RecursionError:
            raise InvalidExchange("invalid exchange or producer metadata") from None
        driver, source = driver_source(args.driver)
        original = run_driver(driver, source, control)
        observed = run_driver(driver, source, captured) if original else None
    except (InvalidExchange, OfflineReplayBlocked, InvalidEffect) as error:
        print(f"SeamReplay: {error}.", file=sys.stderr)
        return 2

    status = "invalid_control"
    exit_status = 2
    if original:
        status = "pass" if observed else "effect_missing"
        exit_status = 0 if observed else 1
    visible = changed in args.show_field
    receipt = {
        "consumer_revision": args.consumer_revision,
        "control": {"producer": control_source, "effect": original},
        "captured": {"producer": captured_source, "effect": observed},
        "status": status,
        "first_difference": changed if visible else None,
        "difference_redacted": changed is not None and not visible,
    }
    print(json.dumps(receipt, sort_keys=True))
    return exit_status


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--_worker":
        raise SystemExit(worker(Path(sys.argv[2])))
    raise SystemExit(main())

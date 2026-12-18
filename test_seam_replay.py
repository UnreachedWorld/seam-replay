"""Exercise the local JSON replay command with invented exchanges and consumers."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import seam_replay


ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
CONSUMER = "3" * 40
FIXED_CONSUMER = "4" * 40


class SeamReplayTests(unittest.TestCase):
    """Check the command's effect verdicts, capture metadata and output."""

    def setUp(self):
        """Give each command an isolated directory for edited examples."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.scratch = Path(temporary.name)

    def run_replay(self, driver=EXAMPLES / "original_driver.py", capture=EXAMPLES / "captured.json", *, fields=True, consumer=CONSUMER):
        """Invoke the real command with the original control exchange."""
        args = [sys.executable, str(ROOT / "seam_replay.py"), str(EXAMPLES / "control.json"), str(capture),
                "--consumer-revision", consumer, "--driver", str(driver)]
        if fields:
            args += ["--show-field", "/window/delay_seconds"]
        return subprocess.run(args, capture_output=True, text=True, timeout=45, check=False)

    def write_driver(self, body):
        """Write a disposable trusted driver for one output or network case."""
        driver = self.scratch / "driver.py"
        driver.write_text(body, encoding="utf-8")
        return driver

    def test_captured_exchange_loses_the_follow_up(self):
        """Report the failed effect even though both consumer calls return normally."""
        result = self.run_replay()
        self.assertEqual(result.returncode, 1, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "effect_missing")
        self.assertIs(receipt["control"]["effect"], True)
        self.assertIs(receipt["captured"]["effect"], False)
        self.assertEqual(receipt["first_difference"], "/window/delay_seconds")
        self.assertEqual(receipt["consumer_revision"], CONSUMER)
        self.assertEqual(receipt["control"]["producer"]["revision"], "1" * 40)
        self.assertEqual(receipt["captured"]["producer"], {
            "revision": "2" * 40, "version": "1.3.0", "captured_at": "2026-01-04T10:00:00Z",
        })
        self.assertEqual(result.stderr, "")

    def test_fixed_driver_recovers_the_effect_without_restoring_the_field(self):
        """Keep the same missing-field capture and verify the fixed consumer passes."""
        result = self.run_replay(EXAMPLES / "fixed_driver.py", consumer=FIXED_CONSUMER)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "pass")
        self.assertEqual(receipt["consumer_revision"], FIXED_CONSUMER)
        self.assertIs(receipt["captured"]["effect"], True)
        self.assertEqual(receipt["first_difference"], "/window/delay_seconds")

    def test_unapproved_paths_and_driver_output_are_hidden(self):
        """Print neither payload bodies nor field names unless the operator approved them."""
        driver = self.write_driver('''import atexit
import os
import sys

def effect(payload):
    atexit.register(print, payload)
    print(payload)
    print(payload, file=sys.stderr)
    os.write(2, repr(payload).encode())
    return bool(payload["window"])
''')
        result = self.run_replay(driver, fields=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertIsNone(receipt["first_difference"])
        self.assertTrue(receipt["difference_redacted"])
        self.assertNotIn("delay_seconds", result.stdout)
        self.assertNotIn("made-up control marker", result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")

    def test_driver_network_access_is_blocked(self):
        """Stop Python socket creation during replay without making a network request."""
        driver = self.write_driver('''import socket

def effect(payload):
    with socket.socket():
        return True
''')
        result = self.run_replay(driver)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("offline replay blocked", result.stderr)

    def test_driver_error_is_body_free(self):
        """Replace a consumer exception containing payload text with a safe error."""
        driver = self.write_driver('''def effect(payload):
    raise ValueError(payload["request_note"])
''')
        result = self.run_replay(driver)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "SeamReplay: the driver could not report a Boolean effect.\n")

    def test_failing_control_is_not_a_compatibility_result(self):
        """Require the control to exhibit the effect before testing compatibility."""
        driver = self.write_driver("def effect(payload):\n    return False\n")
        result = self.run_replay(driver)
        self.assertEqual(result.returncode, 2)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "invalid_control")
        self.assertIsNone(receipt["captured"]["effect"])

    def test_invalid_capture_time_cannot_produce_a_receipt(self):
        """Require a real UTC capture timestamp in the source metadata."""
        fixture = json.loads((EXAMPLES / "captured.json").read_text(encoding="utf-8"))
        fixture["producer"]["captured_at"] = "2026-02-31T10:00:00Z"
        capture = self.scratch / "bad.json"
        capture.write_text(json.dumps(fixture), encoding="utf-8")
        result = self.run_replay(capture=capture)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "SeamReplay: invalid exchange or producer metadata.\n")

    def test_identical_exchanges_have_no_difference(self):
        """Distinguish a hidden differing path from an unchanged exchange."""
        result = self.run_replay(capture=EXAMPLES / "control.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertIsNone(receipt["first_difference"])
        self.assertFalse(receipt["difference_redacted"])

    def test_control_cannot_leave_state_for_the_captured_exchange(self):
        """Start each exchange with fresh consumer state, even for a stateful driver."""
        driver = self.write_driver('''planned = False

def effect(payload):
    global planned
    if "delay_seconds" in payload["window"]:
        planned = True
    return planned
''')
        result = self.run_replay(driver)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(json.loads(result.stdout)["status"], "effect_missing")

    def test_driver_bytes_stay_fixed_across_both_exchanges(self):
        """Use the same driver source even if the file changes between calls."""
        driver = self.write_driver('''from pathlib import Path

def effect(payload):
    if "delay_seconds" in payload["window"]:
        Path(__file__).write_text("def effect(payload):\\n    return True\\n", encoding="utf-8")
        return True
    return False
''')
        result = self.run_replay(driver)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(json.loads(result.stdout)["status"], "effect_missing")

    def test_driver_can_use_dataclasses_with_postponed_annotations(self):
        """Allow dataclasses to resolve annotations in the registered driver module."""
        driver = self.write_driver('''from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

@dataclass
class FollowUp:
    label: ClassVar[str] = "follow-up"
    delay_seconds: int | None

def effect(payload):
    plan = FollowUp(payload["window"].get("delay_seconds"))
    return plan.delay_seconds is not None
''')
        result = self.run_replay(driver)
        self.assertEqual(result.returncode, 1, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertIs(receipt["control"]["effect"], True)
        self.assertIs(receipt["captured"]["effect"], False)

    def test_native_process_helper_is_refused_before_argument_handling(self):
        """Reject the native helper without supplying a command or launch arguments."""
        driver = self.write_driver('''import _posixsubprocess

def effect(payload):
    _posixsubprocess.fork_exec()
    return True
''')
        result = self.run_replay(driver)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("offline replay blocked", result.stderr)

    def worker_with_child(self, pause_after_launch):
        """Make a harmless stand-in for the worker that leaves a sleeper in its group."""
        pid_file = self.scratch / "sleeper.pid"
        original_popen = subprocess.Popen
        program = '''
sleep 30 &
printf '%s\n' "$!" > "$1"
if [ "$2" = pause ]; then
    wait
fi
'''

        def start(command, **kwargs):
            """Wait for the sleeper to exist before the test lets the parent proceed."""
            if "--_worker" not in command:
                return original_popen(command, **kwargs)
            mode = "pause" if pause_after_launch else "exit"
            worker = original_popen(["sh", "-c", program, "worker-fixture", str(pid_file), mode], **kwargs)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if pid_file.exists() and pid_file.stat().st_size:
                    break
                time.sleep(0.01)
            return worker

        return pid_file, start

    def assert_child_stopped(self, pid_file):
        """Wait for termination and clean up the test sleeper if the assertion fails."""
        pid = int(pid_file.read_text())
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False)
            if not status.stdout.strip() or status.stdout.lstrip().startswith("Z"):
                return
            time.sleep(0.05)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.fail("the worker left a live child")

    def check_worker_cleanup(self, pause_after_launch, expected_error):
        """Exercise the parent process handling without using a driver to launch a child."""
        pid_file, start = self.worker_with_child(pause_after_launch)
        try:
            with patch.object(seam_replay.subprocess, "Popen", side_effect=start):
                with patch.object(seam_replay, "DRIVER_TIMEOUT_SECONDS", 0.2):
                    with self.assertRaisesRegex(seam_replay.InvalidEffect, expected_error):
                        seam_replay.run_driver(self.scratch / "driver.py", "", {})
        finally:
            self.assert_child_stopped(pid_file)

    def test_worker_group_is_stopped_when_the_leader_exits(self):
        """Reject a successful worker status if its process group still has a child."""
        self.check_worker_cleanup(False, "left a child process")

    def test_worker_group_is_stopped_on_timeout(self):
        """Stop the worker and its child when the worker fails to finish on time."""
        self.check_worker_cleanup(True, "timed out")

    def test_worker_group_is_cleaned_before_the_leader_is_reaped(self):
        """Keep the worker's process-group identity owned until cleanup is complete."""
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        observed = []
        original_stop = seam_replay.stop_worker_group

        def observe(group_id):
            """Check that the exited leader is still the parent's child at cleanup."""
            status = os.waitid(os.P_PID, group_id, flags)
            observed.append((group_id, status.si_pid))
            return original_stop(group_id)

        driver = self.write_driver("def effect(payload):\n    return True\n")
        with patch.object(seam_replay, "stop_worker_group", side_effect=observe):
            self.assertTrue(seam_replay.run_driver(driver, driver.read_text(), {}))
        self.assertEqual(len(observed), 1)
        worker_pid, observed_pid = observed[0]
        self.assertEqual(worker_pid, observed_pid)
        with self.assertRaises(ChildProcessError):
            os.waitid(os.P_PID, worker_pid, flags)

    def test_worker_group_is_cleaned_if_observation_is_interrupted(self):
        """Stop and reap the owned worker on Ctrl-C or an unexpected observation error."""
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        for problem in (KeyboardInterrupt, RuntimeError):
            with self.subTest(problem=problem.__name__):
                calls = []
                worker = Mock(pid=12345)
                worker.wait.side_effect = lambda: calls.append("reap")
                with (
                    patch.object(seam_replay, "worker_cleanup_support", return_value=(flags, "ps")),
                    patch.object(seam_replay.subprocess, "Popen", return_value=worker),
                    patch.object(seam_replay, "observe_worker_exit", side_effect=problem),
                    patch.object(seam_replay.os, "waitid", return_value=None),
                    patch.object(seam_replay, "stop_worker_group", side_effect=lambda pid: calls.append(("stop", pid))),
                ):
                    with self.assertRaises(problem):
                        seam_replay.run_driver(self.scratch / "driver.py", "", {})
                self.assertEqual(calls, [("stop", worker.pid), "reap"])

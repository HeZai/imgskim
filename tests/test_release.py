"""回放 GitHub Actions 的运行及任务响应，不请求网络。"""

import io
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.check_release_ci import wait_for_ci

SHA = "52e2876c74b4e29d50da1757eca52963056fb513"
RUN = {
    "id": 51039318409,
    "path": ".github/workflows/ci.yml",
    "head_sha": SHA,
    "head_branch": "main",
    "event": "push",
    "run_number": 11,
    "run_attempt": 1,
    "status": "completed",
    "conclusion": "success",
    "html_url": "https://github.com/HeZai/imgskim/actions/runs/51039318409",
}


def pages(key, rows):
    return json.dumps([{key: rows, "total_count": len(rows)}])


def job(name, *steps, attempt=1):
    return {
        "name": name,
        "run_id": RUN["id"],
        "head_sha": SHA,
        "run_attempt": attempt,
        "status": "completed",
        "conclusion": "success",
        "steps": [
            {"name": step, "status": "completed", "conclusion": "success"} for step in ("Checkout repository", *steps)
        ],
    }


ENCODERS = "Install and check encoders"
PY39 = ("Set up Python 3.9", "Run unit and contract tests (Python 3.9)")
PY312 = ("Set up Python 3.12", "Run unit and contract tests (Python 3.12)")
CORE = [
    job("Test (ubuntu-24.04, Python 3.9)", ENCODERS, *PY39),
    job("Test (ubuntu-latest, Python 3.12)", ENCODERS, *PY312),
    job(
        "Ruff Lint & Format",
        "Set up Python 3.12",
        "Install Ruff",
        "Run Ruff check (including bin/imgskim)",
        "Run Ruff format check (including bin/imgskim)",
        "Validate JSON files",
        "Validate install.sh syntax",
    ),
]
MAC = job("Test (macos-latest, Python 3.9 & 3.12)", ENCODERS, *PY39, *PY312, "Verify both macOS test results")


def run_ci_check(*args, output=""):
    script = str(Path(__file__).resolve().parents[1] / "scripts" / "check_release_ci.py")
    with patch("sys.argv", [script, SHA, *args]), patch.dict(os.environ, GITHUB_OUTPUT=output):
        runpy.run_path(script, run_name="__main__")


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.elapsed = 0

        def advance(seconds):
            self.elapsed += seconds
            self.assertLessEqual(self.elapsed, (2 + 35) * 60)

        for target, replacement in (
            ("time.monotonic", lambda: self.elapsed),
            ("time.sleep", advance),
            ("sys.stdout", io.StringIO()),
        ):
            clock = patch(target, replacement)
            clock.start()
            self.addCleanup(clock.stop)

    def test_verify_exports_the_successful_main_ci_attempt(self):
        success = pages("workflow_runs", [dict(RUN, run_attempt=2)])
        responses = [success, pages("jobs", [*CORE, dict(MAC, run_attempt=2)]), success]
        with tempfile.TemporaryDirectory() as temp, patch("subprocess.check_output", side_effect=responses):
            output = Path(temp) / "outputs"
            output.touch()
            run_ci_check(output=str(output))
            self.assertCountEqual(output.read_text().splitlines(), [f"ci_run_id={RUN['id']}", "ci_attempt=2"])

    def test_publish_accepts_the_same_successful_attempt(self):
        with patch("subprocess.check_output", side_effect=[pages("workflow_runs", [RUN])]):
            run_ci_check(str(RUN["id"]), "1")
        self.assertEqual(self.elapsed, 0)

    def test_publish_requires_both_verification_outputs(self):
        for run_id, attempt in (("", "1"), (str(RUN["id"]), "")):
            with (
                self.subTest(run_id=run_id, attempt=attempt),
                patch("subprocess.check_output", return_value=pages("workflow_runs", [RUN])),
            ):
                with self.assertRaisesRegex(SystemExit, "缺少.*完整 Release"):
                    run_ci_check(run_id, attempt)

    def test_publish_requires_the_verified_attempt_to_still_be_successful(self):
        for runs, reason in (
            ([], "缺少"),
            ([dict(RUN, conclusion="failure")], "failure"),
            ([dict(RUN, status="in_progress", conclusion=None)], "in_progress"),
            ([dict(RUN, run_attempt=2, conclusion="failure")], "failure"),
            ([dict(RUN, run_attempt=2, status="queued", conclusion=None)], "queued"),
            ([dict(RUN, run_attempt=2)], "success"),
            ([RUN, dict(RUN, id=51039318410, run_number=12)], "success"),
        ):
            with self.subTest(runs=runs), patch("subprocess.check_output", return_value=pages("workflow_runs", runs)):
                with self.assertRaisesRegex(SystemExit, f"{reason}.*完整 Release"):
                    run_ci_check(str(RUN["id"]), "1")
                self.assertEqual(self.elapsed, 0)

    def test_newer_failure_blocks_previous_success(self):
        failed = dict(RUN, id=51039318410, run_number=12, conclusion="failure")
        with patch("subprocess.check_output", return_value=pages("workflow_runs", [RUN, failed])):
            with self.assertRaisesRegex(RuntimeError, "failure"):
                wait_for_ci(SHA)

    def test_missing_main_push_waits_two_minutes(self):
        other = [
            dict(RUN, head_branch="dev"),
            dict(RUN, event="workflow_dispatch"),
            dict(RUN, event="pull_request"),
            dict(RUN, head_sha="1" * 40),
            dict(RUN, path=".github/workflows/other.yml"),
        ]
        with patch("subprocess.check_output", return_value=pages("workflow_runs", other)):
            with self.assertRaisesRegex(RuntimeError, "缺少发布依据"):
                wait_for_ci(SHA)
        self.assertEqual(self.elapsed, 120)

    def test_queued_run_times_out_after_35_minutes(self):
        queued = dict(RUN, conclusion=None, status="queued")
        with patch("subprocess.check_output", return_value=pages("workflow_runs", [queued])):
            with self.assertRaisesRegex(RuntimeError, "超时"):
                wait_for_ci(SHA)
        self.assertEqual(self.elapsed, 35 * 60)

    def test_discovery_does_not_consume_the_queue_budget(self):
        queued = dict(RUN, conclusion=None, status="queued")

        def respond(command, **kwargs):
            if "/jobs?" in command[-1]:
                return pages("jobs", [*CORE, MAC])
            if self.elapsed < 105:
                return pages("workflow_runs", [])
            return pages("workflow_runs", [queued if self.elapsed < 105 + 2085 else RUN])

        with patch("subprocess.check_output", side_effect=respond):
            self.assertEqual(wait_for_ci(SHA), (RUN["id"], 1))
        self.assertEqual(self.elapsed, 105 + 2085)

    def test_rejected_if_github_results_are_incomplete(self):
        with patch("subprocess.check_output", return_value=json.dumps([{"workflow_runs": [RUN], "total_count": 2}])):
            with self.assertRaisesRegex(RuntimeError, "不完整"):
                wait_for_ci(SHA)

    def test_successful_run_without_required_jobs_is_blocked(self):
        with patch("subprocess.check_output", side_effect=[pages("workflow_runs", [RUN]), pages("jobs", [])]):
            with self.assertRaisesRegex(RuntimeError, "缺少"):
                wait_for_ci(SHA)

    def test_rerun_must_not_reuse_older_macos_steps(self):
        current = dict(RUN, run_attempt=2)
        repeated = dict(MAC, run_attempt=2)
        repeated["steps"] = [
            dict(step, conclusion="skipped") if step["name"] == PY312[1] else step for step in MAC["steps"]
        ]
        responses = [pages("workflow_runs", [current]), pages("jobs", [*CORE, repeated, MAC])]
        with patch("subprocess.check_output", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "Python 3.12"):
                wait_for_ci(SHA)

    def test_no_success_without_an_unambiguous_current_attempt(self):
        current = dict(RUN, run_attempt=2)
        repeated = dict(MAC, run_attempt=2)
        for reruns in (
            [],
            [repeated, repeated],
            [dict(repeated, head_sha="0" * 40)],
            [dict(repeated, conclusion="cancelled")],
        ):
            responses = [pages("workflow_runs", [current]), pages("jobs", [*CORE, MAC, *reruns])]
            with self.subTest(reruns=len(reruns)), patch("subprocess.check_output", side_effect=responses):
                with self.assertRaises(RuntimeError):
                    wait_for_ci(SHA)

    def test_late_rerun_failure_supersedes_success(self):
        first = pages("workflow_runs", [RUN])
        failed = dict(RUN, run_attempt=2, conclusion="cancelled")
        responses = [first, pages("jobs", [*CORE, MAC]), pages("workflow_runs", [failed])]
        with patch("subprocess.check_output", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                wait_for_ci(SHA)

    def test_early_tag_then_successful_macos_retry_reuses_core_checks(self):
        pending = dict(RUN, run_attempt=2, status="in_progress", conclusion=None)
        success = pages("workflow_runs", [dict(RUN, run_attempt=2)])
        cancelled = dict(MAC, conclusion="cancelled", steps=[])
        responses = [
            pages("workflow_runs", []),
            pages("workflow_runs", [pending]),
            success,
            pages("jobs", [*CORE, cancelled, dict(MAC, run_attempt=2)]),
            success,
        ]
        with patch("subprocess.check_output", side_effect=responses):
            self.assertEqual(wait_for_ci(SHA), (RUN["id"], 2))

    def test_latest_attempt_cannot_go_backwards(self):
        current = dict(RUN, run_attempt=2, status="queued", conclusion=None)
        older = pages("workflow_runs", [RUN])
        responses = [pages("workflow_runs", [current]), older, pages("jobs", [*CORE, MAC]), older]
        with patch("subprocess.check_output", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "回退"):
                wait_for_ci(SHA)

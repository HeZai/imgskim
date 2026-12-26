"""回放 GitHub Actions 的运行及任务响应，不请求网络。"""

import io
import json
import os
import re
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.check_release_ci import REQUIRED, wait_for_ci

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
PY39_JOB = job("Test (ubuntu-24.04, Python 3.9)", ENCODERS, *PY39)
PY312_JOB = job("Test (ubuntu-latest, Python 3.12)", ENCODERS, *PY312)
LINT_JOB = job(
    "Ruff Lint & Format",
    "Set up Python 3.12",
    "Install Ruff",
    "Run Ruff check (including bin/imgskim)",
    "Run Ruff format check (including bin/imgskim)",
    "Validate JSON files",
    "Validate install.sh syntax",
)
CORE = [PY39_JOB, PY312_JOB, LINT_JOB]
OTHER = [PY39_JOB, LINT_JOB]


def run_ci_check(*args, output=""):
    script = str(Path(__file__).resolve().parents[1] / "scripts" / "check_release_ci.py")
    with patch("sys.argv", [script, SHA, *args]), patch.dict(os.environ, GITHUB_OUTPUT=output):
        runpy.run_path(script, run_name="__main__")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.workflow = (self.root / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    def test_release_checks_match_ci_jobs_and_steps(self):
        # 按当前工作流的命名步骤和 include 矩阵展开。结构变更时要求同步复核发布门禁。
        jobs = {}
        for block in re.split(r"^  [\w-]+:\s*$", self.workflow.split("\njobs:\n")[1], flags=re.M)[1:]:
            # 手动专用任务不会在 main 推送时执行，不参与发版门禁。
            if "    if: github.event_name == 'workflow_dispatch'\n" in block:
                continue
            name = re.search(r"^    name: (.+)$", block, re.M)[1]
            steps = re.findall(r"^      - name: (.+)$", block, re.M)
            rows = re.findall(r'^          - os: (\S+)\n            python-version: "([^"]+)"$', block, re.M)
            for runner, version in rows or [("", "")]:

                def expand(value, runner=runner, version=version):
                    return value.replace("${{ matrix.os }}", runner).replace("${{ matrix.python-version }}", version)

                self.assertNotIn(expand(name), jobs)
                jobs[expand(name)] = [expand(step) for step in steps]
        self.assertEqual(jobs, {name: ["Checkout repository", *steps] for name, steps in REQUIRED.items()})

    def test_workflow_actions_use_immutable_references(self):
        for workflow in ("ci.yml", "release.yml"):
            source = (self.root / ".github/workflows" / workflow).read_text(encoding="utf-8")
            actions = re.findall(r"^\s*(?:- )?uses: (\S+)", source, re.M)
            self.assertTrue(actions)
            for action in actions:
                self.assertRegex(action, r"^[^@]+@[0-9a-f]{40}$")

    def test_ci_uses_the_pre_commit_ruff_version(self):
        config = (self.root / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        version = re.search(r"ruff-pre-commit\s+rev: v([0-9.]+)", config)[1]
        self.assertIn(f"run: python -m pip install ruff=={version}\n", self.workflow)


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
        responses = [success, pages("jobs", [*OTHER, dict(PY312_JOB, run_attempt=2)]), success]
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
                return pages("jobs", CORE)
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

    def test_rerun_must_not_reuse_older_job_steps(self):
        current = dict(RUN, run_attempt=2)
        repeated = dict(PY312_JOB, run_attempt=2)
        repeated["steps"] = [
            dict(step, conclusion="skipped") if step["name"] == PY312[1] else step for step in PY312_JOB["steps"]
        ]
        responses = [pages("workflow_runs", [current]), pages("jobs", [*OTHER, repeated, PY312_JOB])]
        with patch("subprocess.check_output", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "Python 3.12"):
                wait_for_ci(SHA)

    def test_no_success_without_an_unambiguous_current_attempt(self):
        current = dict(RUN, run_attempt=2)
        repeated = dict(PY312_JOB, run_attempt=2)
        for reruns in (
            [],
            [repeated, repeated],
            [dict(repeated, head_sha="0" * 40)],
            [dict(repeated, conclusion="cancelled")],
        ):
            responses = [pages("workflow_runs", [current]), pages("jobs", [*OTHER, PY312_JOB, *reruns])]
            with self.subTest(reruns=len(reruns)), patch("subprocess.check_output", side_effect=responses):
                with self.assertRaises(RuntimeError):
                    wait_for_ci(SHA)

    def test_late_rerun_failure_supersedes_success(self):
        first = pages("workflow_runs", [RUN])
        failed = dict(RUN, run_attempt=2, conclusion="cancelled")
        responses = [first, pages("jobs", CORE), pages("workflow_runs", [failed])]
        with patch("subprocess.check_output", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                wait_for_ci(SHA)

    def test_early_tag_then_successful_retry_reuses_passed_jobs(self):
        pending = dict(RUN, run_attempt=2, status="in_progress", conclusion=None)
        success = pages("workflow_runs", [dict(RUN, run_attempt=2)])
        cancelled = dict(PY312_JOB, conclusion="cancelled", steps=[])
        responses = [
            pages("workflow_runs", []),
            pages("workflow_runs", [pending]),
            success,
            pages("jobs", [*OTHER, cancelled, dict(PY312_JOB, run_attempt=2)]),
            success,
        ]
        with patch("subprocess.check_output", side_effect=responses):
            self.assertEqual(wait_for_ci(SHA), (RUN["id"], 2))

    def test_latest_attempt_cannot_go_backwards(self):
        current = dict(RUN, run_attempt=2, status="queued", conclusion=None)
        older = pages("workflow_runs", [RUN])
        responses = [pages("workflow_runs", [current]), older, pages("jobs", CORE), older]
        with patch("subprocess.check_output", side_effect=responses):
            with self.assertRaisesRegex(RuntimeError, "回退"):
                wait_for_ci(SHA)

"""等待与发布提交匹配的 main CI，并在发布前复核同一次成功尝试。"""

import json
import os
import subprocess
import sys
import time

API_TIMEOUT = 30


def records(endpoint, key, remaining):
    command = ["gh", "api", "--paginate", "--slurp", f"repos/{{owner}}/{{repo}}/actions/{endpoint}&per_page=100"]
    pages = json.loads(subprocess.check_output(command, timeout=min(remaining, API_TIMEOUT)))
    items = [item for page in pages for item in page[key]]
    if not pages or any(page["total_count"] != len(items) for page in pages):
        raise RuntimeError(f"{key} 分页结果不完整")
    return items


def attempt_key(run):
    return run["run_number"], run["run_attempt"]


def latest_run(sha, remaining):
    runs = records(f"workflows/ci.yml/runs?branch=main&event=push&head_sha={sha}", "workflow_runs", remaining)
    matches = (
        run
        for run in runs
        if run["path"] == ".github/workflows/ci.yml"
        and run["head_sha"] == sha
        and run["head_branch"] == "main"
        and run["event"] == "push"
    )
    return max(matches, key=attempt_key, default=None)


def test_steps(*versions):
    steps = ["Install and check encoders"]
    for version in versions:
        steps.extend([f"Set up Python {version}", f"Run unit and contract tests (Python {version})"])
    return steps


REQUIRED = {
    "Test (ubuntu-24.04, Python 3.9)": test_steps("3.9"),
    "Test (ubuntu-latest, Python 3.12)": test_steps("3.12"),
    "Test (macos-latest, Python 3.9 & 3.12)": [*test_steps("3.9", "3.12"), "Verify both macOS test results"],
    "Ruff Lint & Format": [
        "Set up Python 3.12",
        "Install Ruff",
        "Run Ruff check (including bin/imgskim)",
        "Run Ruff format check (including bin/imgskim)",
        "Validate JSON files",
        "Validate install.sh syntax",
    ],
}


def passed(item):
    return item["status"] == "completed" and item["conclusion"] == "success"


def verify_jobs(run, remaining):
    jobs = records(f"runs/{run['id']}/jobs?filter=all", "jobs", remaining)
    if not any(job["run_attempt"] == run["run_attempt"] for job in jobs if job["name"] in REQUIRED):
        raise RuntimeError("缺少最新尝试的任务记录")
    # 只重跑失败任务时，其他任务沿用同一运行中的最近结果。不同尝试的步骤不能拼接。
    for name, steps in REQUIRED.items():
        history = [job for job in jobs if job["name"] == name]
        if not history:
            raise RuntimeError(f"缺少任务 {name}")
        if len({job["run_attempt"] for job in history}) != len(history):
            raise RuntimeError(f"{name} 同次尝试有重复记录")
        job = max(history, key=lambda item: item["run_attempt"])
        if job["run_id"] != run["id"] or job["head_sha"] != run["head_sha"] or job["run_attempt"] > run["run_attempt"]:
            raise RuntimeError(f"{name} 与目标运行不符")
        if not passed(job):
            raise RuntimeError(f"{name} 未成功 ({job['conclusion'] or job['status']})")
        for step in ["Checkout repository", *steps]:
            matches = [s for s in job["steps"] if s["name"] == step]
            if len(matches) != 1 or not passed(matches[0]):
                raise RuntimeError(f"{name} 未确认步骤 {step} 成功")


def wait_for_ci(sha):
    deadline = time.monotonic() + 120
    reason = f"缺少发布依据，2 分钟内未找到 {sha} 的 main push CI。请核对合并提交，手动运行无法替代。"
    previous = verified = None
    while (remaining := deadline - time.monotonic()) > 0:
        run = latest_run(sha, remaining)
        if run:
            if previous is None:
                deadline = time.monotonic() + 35 * 60
            elif attempt_key(run) < attempt_key(previous):
                raise RuntimeError(f"最新 CI 记录回退，无法确认 {previous['html_url']} 的结果")
            label = f"{run['html_url']} 第 {run['run_attempt']} 次尝试"
            if previous != run:
                print(f"{label}  {run['conclusion'] or run['status']}", flush=True)
            previous = run
            reason = f"{label} 等待 35 分钟超时"
            if passed(run):
                # 读取任务后再次查询，排除这段时间有新运行或重跑的情况。
                identity = run["id"], run["run_attempt"]
                if verified == identity:
                    return identity
                verify_jobs(run, deadline - time.monotonic())
                verified = identity
                continue
            if run["status"] not in {"queued", "in_progress", "waiting", "pending", "requested"}:
                raise RuntimeError(f"{label} 未通过 ({run['conclusion'] or run['status']})")
            verified = None
        elif previous:
            raise RuntimeError(f"已找到的 main CI 记录消失 {previous['html_url']}")
        time.sleep(min(15, max(0, deadline - time.monotonic())))
    raise RuntimeError(reason)


def recheck_ci(sha, run_id, attempt):
    run = latest_run(sha, API_TIMEOUT)
    if run is None:
        raise RuntimeError(f"缺少 {sha} 的 main push CI，无法复核运行 {run_id} 第 {attempt} 次尝试")
    if (run["id"], run["run_attempt"]) != (run_id, attempt) or not passed(run):
        raise RuntimeError(
            f"发布前 main CI 已变化，初验时运行 {run_id} 第 {attempt} 次尝试成功，"
            f"最新为 {run['html_url']} 第 {run['run_attempt']} 次尝试 ({run['conclusion'] or run['status']})"
        )


if __name__ == "__main__":
    try:
        if len(sys.argv) == 2:
            run_id, attempt = wait_for_ci(sys.argv[1])
            if output := os.environ.get("GITHUB_OUTPUT"):
                with open(output, "a", encoding="utf-8") as stream:
                    print(f"ci_run_id={run_id}", file=stream)
                    print(f"ci_attempt={attempt}", file=stream)
        else:
            _, sha, run_id, attempt = sys.argv
            if not run_id or not attempt:
                raise RuntimeError("缺少已验证的 main CI 运行 ID 或尝试号")
            recheck_ci(sha, int(run_id), int(attempt))
    except (RuntimeError, subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(
            f"无法确认完整 CI 通过 ({exc})。检查原 main push 运行，必要时重跑失败任务，全部通过后重跑完整 Release。"
        )

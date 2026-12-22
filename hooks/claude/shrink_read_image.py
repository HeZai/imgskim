#!/usr/bin/env python3
"""Claude Code PreToolUse Hook：无损拦截 Read 读大图，重定向到轻量 WebP 临时副本。"""

import json
import os
import shutil
import subprocess
import sys

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif"}


def resolve_imgskim():
    env_bin = os.environ.get("IMGSKIM_BIN")
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    repo_bin = os.path.abspath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "bin", "imgskim"))
    if os.path.isfile(repo_bin):
        return repo_bin
    return shutil.which("imgskim") or os.path.expanduser("~/.local/bin/imgskim")


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return

    file_path = tool_input.get("file_path")
    if not isinstance(file_path, str) or not file_path:
        return

    # 非图片文件直接退出，零外部进程开销
    if os.path.splitext(file_path.lower())[1] not in IMAGE_EXTS:
        return

    resolved = file_path
    if not os.path.isabs(resolved):
        cwd = payload.get("cwd") or os.getcwd()
        resolved = os.path.join(cwd, resolved)
    if not os.path.isfile(resolved):
        return

    try:
        out = subprocess.check_output(
            [resolve_imgskim(), resolved, "--min-bytes", "200000", "--json"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=8,
        )
        res = json.loads(out)
    except Exception:
        return

    if not res.get("changed"):
        return

    updated = dict(tool_input)
    updated["file_path"] = res["path"]
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "updatedInput": updated,
                }
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

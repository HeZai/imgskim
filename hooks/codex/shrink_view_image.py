#!/usr/bin/env python3
"""Codex PreToolUse Hook：拦截 view_image，将大图替换为轻量 WebP 临时副本。"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_hook import run_imgskim


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return

    img_path = tool_input.get("path")
    if not isinstance(img_path, str) or not img_path:
        return

    # 相对路径按会话 cwd 解析
    resolved = img_path
    if not os.path.isabs(resolved):
        cwd = payload.get("cwd") or os.getcwd()
        resolved = os.path.join(cwd, resolved)
    if not os.path.isfile(resolved):
        return

    res = run_imgskim(resolved)
    if not res:
        return

    updated = dict(tool_input)
    updated["path"] = res["path"]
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

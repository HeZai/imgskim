#!/usr/bin/env python3
"""Claude Code / Codex 共享 PreToolUse Hook：阻止未落盘的内联 fullPage 整页截图。"""

import json
import os
import sys

ACTION = (
    (os.environ.get("IMGSKIM_FULLPAGE_ACTION") or os.environ.get("AGENT_FULLPAGE_ACTION") or "block").strip().lower()
)

REASON = (
    "Blocked inline fullPage screenshot: tall full-page captures blur after downscaling and inflate multi-turn replay traffic. "
    "Use a viewport screenshot (omit fullPage), an element screenshot (uid/target), or scrolled viewport captures instead; "
    "if you need a full-page image saved for review, pass filePath / filename to write it to disk."
)

WARNING = (
    "Hint: inline fullPage screenshots inflate multi-turn payload size and blur text when resized. "
    "Prefer viewport/element screenshots or pass filePath to save to disk."
)


def is_truthy(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return False


def main():
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if not isinstance(payload, dict):
        return

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return

    full_page = any(is_truthy(tool_input.get(k)) for k in ("fullPage", "full_page", "fullscreen"))
    if not full_page:
        return

    # 显式传入落盘路径时直接放行，不影响正常保存整页长图
    has_disk_target = any(
        isinstance(tool_input.get(k), str) and tool_input.get(k).strip()
        for k in ("filePath", "file_path", "filename", "path")
    )
    if has_disk_target:
        return

    if ACTION == "warn":
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "additionalContext": WARNING,
                    }
                },
                ensure_ascii=False,
            )
        )
    else:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": REASON,
                    }
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()

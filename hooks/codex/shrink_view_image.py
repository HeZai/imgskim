#!/usr/bin/env python3
"""Codex PreToolUse Hook：拦截 view_image，将 cwd 内的本地大图替换为轻量 WebP 临时副本。"""

import json
import os
import stat
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
from imgskim_common import (  # noqa: E402
    MIME_BY_EXT,
    bypass,
    debug_log,
    image_extension,
    image_limits,
    is_remote_or_uri,
    strip_extended_drive_prefix,
)


def _is_truthy(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "on")
    if isinstance(val, int):
        return val != 0
    return False


def _is_within_cwd(cwd_real, target_real):
    """判断规范化后的真实路径是否严格位于 cwd 内。"""
    if os.name == "nt":
        # 仅统一边界比较时的盘符写法，文件操作仍使用原始长路径。
        cwd_real = os.path.normcase(os.path.normpath(strip_extended_drive_prefix(cwd_real)))
        target_real = os.path.normcase(os.path.normpath(strip_extended_drive_prefix(target_real)))
    try:
        return os.path.commonpath([cwd_real, target_real]) == cwd_real
    except ValueError:
        return False


def main():
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if not isinstance(payload, dict):
        return

    # 顶层 tool_target_is_remote 为 true 时直接返回：远程目标也可以是普通相对或绝对路径。
    if _is_truthy(payload.get("tool_target_is_remote")):
        debug_log("codex_skip_remote_flag")
        return

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return

    # review_only 请求不读取目标文件，也不生成压缩副本。
    if _is_truthy(tool_input.get("review_only")) or _is_truthy(payload.get("review_only")):
        debug_log("codex_skip_review_only")
        return

    img_path = tool_input.get("path")
    if not isinstance(img_path, str) or not img_path.strip() or "\0" in img_path:
        return
    if is_remote_or_uri(img_path):
        debug_log("codex_skip_remote")
        return

    # 必须能明确判定有效 cwd，无法判定时让原工具自行授权。
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip() or "\0" in cwd or is_remote_or_uri(cwd) or not os.path.isdir(cwd):
        debug_log("codex_skip_no_cwd")
        return

    cwd_real = os.path.realpath(cwd)
    resolved = img_path if os.path.isabs(img_path) else os.path.join(cwd, img_path)
    target_real = os.path.realpath(resolved)

    # 拒绝越界路径或软链接逃逸到 cwd 之外的目标，交给原工具自行授权。
    if not _is_within_cwd(cwd_real, target_real):
        debug_log("codex_skip_outside_cwd", path=img_path)
        return

    try:
        st = os.stat(target_real)
    except OSError:
        return
    if not stat.S_ISREG(st.st_mode):
        return

    ext = image_extension(resolved, target_real)
    if ext not in MIME_BY_EXT:
        return
    if bypass(resolved, real_path=target_real):
        return

    # 原路径只参与规则匹配，避免转码时重新跟随已切换的截图软链接。
    from imgskim_hook import run_imgskim

    _, max_edge, quality = image_limits(resolved, real_path=target_real)
    res = run_imgskim(target_real, max_edge=max_edge, quality=quality, extension_hint=ext)
    if not res:
        return

    updated = dict(tool_input)
    updated["path"] = res["path"]
    # 按 Codex PreToolUse 协议，合法改写须保持 permissionDecision=allow 与 updatedInput 配对。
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

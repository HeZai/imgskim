#!/usr/bin/env python3
"""Codex PreToolUse Hook：将 view_image 请求的本地大图替换为轻量副本。"""

import json
import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "lib"))
from imgskim_common import (  # noqa: E402
    MIME_BY_EXT,
    bypass,
    debug_log,
    image_extension,
    image_limits,
    is_remote_or_uri,
)


def _is_truthy(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "on")
    if isinstance(val, int):
        return val != 0
    return False


def _resolve_local(path):
    """只接受能完整解析且与原始路径指向同一文件或目录的本地路径。"""
    try:
        real = str(Path(path).resolve(strict=True))
        if is_remote_or_uri(real):
            return None
        # 严格解析也可能消去普通文件后的 /..，必须核对原始路径本身可用。
        if path != real and not os.path.samefile(path, real):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return real


def _is_local_cwd(cwd):
    """相对路径必须以请求提供的本地绝对目录为基准。"""
    if not isinstance(cwd, str) or "\0" in cwd or is_remote_or_uri(cwd) or not os.path.isabs(cwd):
        return False
    if os.name == "nt" and not os.path.splitdrive(cwd)[0]:
        return False
    real = _resolve_local(cwd)
    return bool(real and os.path.isdir(real))


def main():
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if not isinstance(payload, dict) or payload.get("tool_name", "view_image") != "view_image":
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

    resolved = img_path
    if not os.path.isabs(img_path):
        cwd = payload.get("cwd")
        if not _is_local_cwd(cwd):
            debug_log("codex_skip_no_cwd")
            return
        resolved = os.path.join(cwd, img_path)

    # Windows 不能依赖 Hook 进程的当前盘符或其他盘符的工作目录。
    if os.name == "nt" and (not os.path.splitdrive(resolved)[0] or not os.path.isabs(resolved)):
        debug_log("codex_skip_unresolved")
        return
    target_real = _resolve_local(resolved)
    if not target_real:
        debug_log("codex_skip_unresolved")
        return

    try:
        st = os.stat(target_real)
    except OSError:
        return
    if not stat.S_ISREG(st.st_mode):
        debug_log("codex_skip_not_file")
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

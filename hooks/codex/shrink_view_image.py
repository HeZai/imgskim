#!/usr/bin/env python3
"""Codex PreToolUse Hook：拦截 view_image，将 cwd 内的本地大图替换为轻量 WebP 临时副本。"""

import json
import os
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_common import MIME_BY_EXT, bypass, debug_log, image_limits  # noqa: E402
from imgskim_hook import run_imgskim  # noqa: E402

_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def _is_truthy(val):
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "on")
    if isinstance(val, int):
        return val != 0
    return False


def _is_remote_or_uri(path_text):
    """识别远程 URL 或 URI 路径，远程目标绝不读取也不生成副本。"""
    stripped = path_text.strip()
    if stripped.startswith("//"):
        return True
    # Windows 盘符（如 C:\...）不视为 URI，其余 scheme: 统一视为远程/URI 放行。
    if len(stripped) >= 2 and stripped[0].isalpha() and stripped[1] == ":":
        return False
    return bool(_URI_SCHEME_RE.match(stripped))


def _is_within_cwd(cwd_real, target_real):
    """判断规范化后的真实路径是否严格位于 cwd 内。"""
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
    if _is_remote_or_uri(img_path):
        debug_log("codex_skip_remote")
        return

    # 必须能明确判定有效 cwd，无法判定时让原工具自行授权。
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip() or "\0" in cwd or not os.path.isdir(cwd):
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

    ext = os.path.splitext(target_real)[1].lower()
    if ext not in MIME_BY_EXT:
        return
    if bypass(resolved, real_path=target_real):
        return

    # 原路径只参与规则匹配，避免转码时重新跟随已切换的截图软链接。
    _, max_edge, quality = image_limits(resolved, real_path=target_real)
    res = run_imgskim(target_real, max_edge=max_edge, quality=quality)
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

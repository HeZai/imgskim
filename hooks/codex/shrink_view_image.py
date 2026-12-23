#!/usr/bin/env python3
"""Codex Hook：预热内置生图预览，仅在 view_image 时改写读图路径。"""

import json
import os
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_common import MIME_BY_EXT, bypass, debug_log, image_limits  # noqa: E402
from imgskim_hook import generated_preview, run_imgskim  # noqa: E402

_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_CALL_ID_RE = re.compile(r"[a-zA-Z0-9_-]+")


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


def _generated_roots(cwd):
    home = os.environ.get("CODEX_HOME") or Path.home() / ".codex"
    return Path(home) / "generated_images", Path(cwd) / "generated_images"


def _generated_dirs(payload, cwd):
    """仅信任宿主给出的会话编号，不能从工具参数或输出文本推断目录。"""
    session = payload.get("session_id")
    if not isinstance(session, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", session):
        return ()
    codex_root, workspace_root = _generated_roots(cwd)
    return codex_root / session, workspace_root


def _warm_generated(payload, cwd):
    call_id = payload.get("tool_use_id")
    response = payload.get("tool_response")
    if (
        payload.get("tool_name") != "image_genimagegen"
        or not isinstance(call_id, str)
        or not _CALL_ID_RE.fullmatch(call_id)
        or not isinstance(response, list)
        or not any(isinstance(item, dict) and item.get("type") == "input_image" for item in response)
    ):
        return
    for folder in _generated_dirs(payload, cwd):
        path = folder / f"{call_id}.png"
        # 同一调用只处理实际落盘的那一张，绝不读取编辑参考图，也不替换内联结果。
        if any(
            isinstance(item, dict)
            and item.get("type") == "input_text"
            and isinstance(item.get("text"), str)
            and str(path) in item["text"]
            for item in response
        ):
            generated_preview(path, warm=True)
            return


def _workspace_preview(cwd, resolved):
    cwd_real = os.path.realpath(cwd)
    target_real = os.path.realpath(resolved)
    if not _is_within_cwd(cwd_real, target_real):
        debug_log("codex_skip_outside_cwd", path=resolved)
        return None
    try:
        st = os.stat(target_real)
        # 硬链接的其他路径可能位于生图目录，无法确定来源时保留原图。
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return None
        # 按目录身份排除两个生图目录，避免软链接、.. 或大小写别名进入有损流程。
        for root in _generated_roots(cwd):
            try:
                root_info = root.stat()
            except FileNotFoundError:
                continue
            if any(os.path.samestat(root_info, parent.stat()) for parent in Path(target_real).parents):
                return None
    except OSError:
        return None
    ext = os.path.splitext(target_real)[1].lower()
    if ext not in MIME_BY_EXT or bypass(resolved, real_path=target_real):
        return None

    # 原路径只参与规则匹配，避免转码时重新跟随已切换的截图软链接。
    _, max_edge, quality = image_limits(resolved, real_path=target_real)
    return run_imgskim(target_real, max_edge=max_edge, quality=quality)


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

    # 必须能明确判定有效 cwd，无法判定时让原工具自行授权。
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip() or "\0" in cwd or not os.path.isdir(cwd):
        debug_log("codex_skip_no_cwd")
        return

    if payload.get("hook_event_name") == "PostToolUse":
        _warm_generated(payload, cwd)
        return
    if payload.get("tool_name", "view_image") != "view_image":
        return
    img_path = tool_input.get("path")
    if not isinstance(img_path, str) or not img_path.strip() or "\0" in img_path:
        return
    if _is_remote_or_uri(img_path):
        debug_log("codex_skip_remote")
        return

    resolved = img_path if os.path.isabs(img_path) else os.path.join(cwd, img_path)
    path = Path(resolved)
    if (
        payload.get("tool_name") == "view_image"
        and path.parent in _generated_dirs(payload, cwd)
        and path.suffix == ".png"
        and _CALL_ID_RE.fullmatch(path.stem)
    ):
        if tool_input.get("detail") not in (None, "auto", "low"):
            return
        res = generated_preview(path)
    else:
        res = _workspace_preview(cwd, resolved)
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

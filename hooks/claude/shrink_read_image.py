#!/usr/bin/env python3
"""Claude Code PostToolUse Hook：只压缩 Read 已获准返回的图片。"""

import base64
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_common import EXT_BY_MIME, bypass, debug_log, image_limits, record_stats  # noqa: E402
from imgskim_hook import shrink_bytes  # noqa: E402

_SMALL_LOSSY_MIMES = {"image/jpeg", "image/jpg", "image/webp"}
_DEFAULT_MIN_BYTES = 200000


def _trusted_dimensions(file_obj):
    """从 Read 响应的 dimensions 中提取可信的正整数宽高。"""
    dims = file_obj.get("dimensions")
    if not isinstance(dims, dict):
        return None
    for w_key, h_key in (("originalWidth", "originalHeight"), ("displayWidth", "displayHeight")):
        w = dims.get(w_key)
        h = dims.get(h_key)
        if isinstance(w, int) and isinstance(h, int) and not isinstance(w, bool) and not isinstance(h, bool):
            if w > 0 and h > 0:
                return w, h
    return None


def _should_skip_small_lossy(file_obj, mime_lower, b64_str, max_edge):
    """对已有可信尺寸且字节数足够小的 JPEG/WebP 直接跳过，避免无意义的解码和转码。"""
    if mime_lower not in _SMALL_LOSSY_MIMES:
        return False
    orig_size = file_obj.get("originalSize")
    if isinstance(orig_size, int) and not isinstance(orig_size, bool) and orig_size > 0:
        byte_size = orig_size
    else:
        byte_size = (len(b64_str) * 3) // 4
    if byte_size > _DEFAULT_MIN_BYTES:
        return False
    dims = _trusted_dimensions(file_obj)
    return dims is not None and max(dims) <= max_edge


def main():
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if not isinstance(payload, dict):
        return

    # 原路径只用于匹配旁路与细节档，不从磁盘重新读取源文件。
    response = payload.get("tool_response")
    if not isinstance(response, dict) or response.get("type") != "image":
        return
    file_obj = response.get("file")
    tool_input = payload.get("tool_input")
    path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(file_obj, dict) or not isinstance(path, str) or not path.strip():
        return

    # 先校验 MIME，未知格式直接安全放行，不尝试解码。
    mime = file_obj.get("type")
    if not isinstance(mime, str) or mime.lower() not in EXT_BY_MIME:
        debug_log("claude_read_skip_unknown_mime", reason="unknown" if isinstance(mime, str) else "invalid_type")
        return
    b64_str = file_obj.get("base64")
    if not isinstance(b64_str, str) or not b64_str:
        return

    cwd = payload.get("cwd")
    base_dir = cwd if isinstance(cwd, str) and cwd else os.getcwd()
    full_path = os.path.join(base_dir, path)
    if bypass(full_path):
        return

    _, max_edge, _ = image_limits(full_path)
    if _should_skip_small_lossy(file_obj, mime.lower(), b64_str, max_edge):
        debug_log("claude_read_skip_small_lossy", path=full_path)
        return

    try:
        raw = base64.b64decode(b64_str, validate=True)
    except (TypeError, ValueError):
        return
    result = shrink_bytes(raw, mime, source_path=full_path, track_stats=False)
    if not result:
        record_stats({"changed": False})
        return

    data, info = result
    orig_dims = info.get("orig_dims")
    new_dims = info.get("new_dims")
    out_mime = info.get("mime")
    if (
        not isinstance(out_mime, str)
        or not isinstance(orig_dims, (list, tuple))
        or len(orig_dims) != 2
        or not isinstance(new_dims, (list, tuple))
        or len(new_dims) != 2
    ):
        record_stats({"changed": False})
        return

    raw_dims = file_obj.get("dimensions")
    dimensions = dict(raw_dims) if isinstance(raw_dims, dict) else {}
    dimensions.setdefault("originalWidth", orig_dims[0])
    dimensions.setdefault("originalHeight", orig_dims[1])
    dimensions["displayWidth"], dimensions["displayHeight"] = new_dims

    updated = dict(
        file_obj,
        base64=base64.b64encode(data).decode("ascii"),
        type=out_mime,
        dimensions=dimensions,
    )
    record_stats(info)
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "updatedToolOutput": dict(response, file=updated),
                }
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

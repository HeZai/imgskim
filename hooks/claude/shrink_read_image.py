#!/usr/bin/env python3
"""Claude Code PostToolUse Hook：只压缩 Read 已获准返回的图片。"""

import json
import os
import sys

_SMALL_LOSSY_MIMES = {"image/jpeg", "image/jpg", "image/webp"}
_DEFAULT_MIN_BYTES = 200000


def _should_skip_small_lossy(mime_lower, b64_str, max_edge):
    """只根据内联图片的实际字节数和像素尺寸快退，显示尺寸可能已经被客户端缩小。"""
    if mime_lower not in _SMALL_LOSSY_MIMES:
        return False
    padding = 2 if b64_str.endswith("==") else int(b64_str.endswith("="))
    if len(b64_str) % 4 or len(b64_str) // 4 * 3 - padding > _DEFAULT_MIN_BYTES:
        return False

    import base64
    from io import BytesIO

    from imgskim_metadata import read_lossy_dims

    # 只探测前 768 字节，长 EXIF 等导致尺寸不明时不跳过。
    try:
        head = base64.b64decode(b64_str[:1024], validate=True)
    except ValueError:
        return False
    dims = read_lossy_dims(BytesIO(head), head)
    return all(dims) and max(dims) <= max_edge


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

    import base64
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
    from imgskim_common import EXT_BY_MIME, bypass, debug_log, image_limits, record_stats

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
    if _should_skip_small_lossy(mime.lower(), b64_str, max_edge):
        debug_log("claude_read_skip_small_lossy", path=full_path)
        return

    try:
        raw = base64.b64decode(b64_str, validate=True)
    except (TypeError, ValueError):
        return
    from imgskim_hook import shrink_bytes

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

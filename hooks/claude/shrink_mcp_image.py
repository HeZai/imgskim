#!/usr/bin/env python3
"""Claude Code PostToolUse Hook：压缩 MCP 图片或将其保存为私有文件。"""

import base64
import json
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_common import EXT_BY_MIME, cleanup_cache, env_int, private_cache
from imgskim_hook import HOOK_SECONDS, shrink_bytes

MIN_B64_LEN = env_int("IMGSKIM_MCP_MIN_B64", env_int("CLAUDE_MCP_IMG_MIN_B64", 180000))
MODE = (os.environ.get("IMGSKIM_MCP_MODE") or os.environ.get("CLAUDE_MCP_IMG_MODE") or "shrink").strip().lower()


def offload(data, mime):
    try:
        cache = private_cache()
        cleanup_cache(cache)
        ext = EXT_BY_MIME.get(mime.lower(), ".bin")
        path = cache / f"mcp-{secrets.token_hex(16)}{ext}"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(data)
        except OSError:
            path.unlink(missing_ok=True)
            raise
    except OSError:
        return {"type": "text", "text": "[imgskim：图片落盘失败，请检查缓存目录权限和剩余空间]"}
    return {"type": "text", "text": f"[imgskim：图片已保存至 {path}]"}


def shrink_b64_block(block, no_resize, deadline):
    if not isinstance(block, dict) or block.get("type") != "image":
        return block

    # 同时兼容 Anthropic ImageBlock(source.data) 与 MCP 原始 ImageContent(data)。
    source = block.get("source")
    anthropic = isinstance(source, dict) and source.get("type") == "base64"
    image = source if anthropic else block
    mime_key = "media_type" if anthropic else "mimeType"
    b64 = image.get("data")
    mime = image.get(mime_key) or "image/png"
    if not isinstance(b64, str) or not isinstance(mime, str):
        return block
    shrink = len(b64) > MIN_B64_LEN
    if not shrink and MODE != "offload":
        return block
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError:
        if MODE == "offload":
            return {"type": "text", "text": "[imgskim：图片 Base64 无效，无法落盘]"}
        return block

    result = shrink_bytes(raw, mime, no_resize=no_resize, deadline=deadline) if shrink else None
    if MODE == "offload":
        # 大小阈值和编码收益只决定是否转码，不影响落盘。
        return offload(result[0], result[1]["mime"]) if result else offload(raw, mime)
    if not result:
        return block

    data, info = result
    updated = {**image, mime_key: info["mime"], "data": base64.b64encode(data).decode("ascii")}
    return dict(block, source=updated) if anthropic else updated


def main():
    deadline = time.monotonic() + HOOK_SECONDS
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return

    # 基于绝对像素坐标的 computer-use 工具只转码，不缩放。
    no_resize = "computer" in str(payload.get("tool_name") or "").lower()
    response = payload.get("tool_response")
    blocks = response.get("content") if isinstance(response, dict) else response
    if not isinstance(blocks, list):
        return
    updated = [shrink_b64_block(block, no_resize, deadline) for block in blocks]
    if updated == blocks:
        return
    result = dict(response, content=updated) if isinstance(response, dict) else updated
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse",
        "updatedToolOutput": result,
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()

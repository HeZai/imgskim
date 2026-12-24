#!/usr/bin/env python3
"""Claude Code PostToolUse Hook：压缩 MCP 图片或将其保存为私有文件。"""

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_common import (  # noqa: E402
    EXT_BY_MIME,
    HOOK_SECONDS,
    MIN_BYTES_RANGE,
    cleanup_cache,
    env_int,
    is_env_bypassed,
    is_truthy_env,
    private_cache,
    record_stats,
)

MIN_B64_LEN = env_int(
    "IMGSKIM_MCP_MIN_B64",
    env_int("CLAUDE_MCP_IMG_MIN_B64", 180000, min_value=MIN_BYTES_RANGE[0], max_value=MIN_BYTES_RANGE[1]),
    min_value=MIN_BYTES_RANGE[0],
    max_value=MIN_BYTES_RANGE[1],
)
MODE = (os.environ.get("IMGSKIM_MCP_MODE") or os.environ.get("CLAUDE_MCP_IMG_MODE") or "shrink").strip().lower()
MAX_WORKERS = env_int("IMGSKIM_MCP_CONCURRENCY", 4, min_value=1, max_value=8)
OUTPUT_KEY = "updatedMCPToolOutput" if is_truthy_env("IMGSKIM_MCP_LEGACY_OUTPUT") else "updatedToolOutput"

# Claude 的 tool_result 与 MCP 原生 CallToolResult 都可能包含非图片块。
CLAUDE_BLOCK_TYPES = ("text", "image", "document", "search_result", "tool_reference", "browser_state")
MCP_BLOCK_TYPES = ("text", "image", "audio", "resource", "resource_link")
_BASE64_WHITESPACE = str.maketrans("", "", " \t\r\n\v\f")


def offload(data, mime, cache=None):
    """将图片安全写入私有缓存文件（0600），写入失败绝不回吐 Base64。"""
    import secrets

    try:
        target_cache = cache if cache is not None else private_cache()
        ext = EXT_BY_MIME.get(mime.lower(), ".bin") if isinstance(mime, str) else ".bin"
        path = target_cache / f"mcp-{secrets.token_hex(16)}{ext}"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(data)
        except OSError:
            path.unlink(missing_ok=True)
            raise
    except OSError:
        return None
    return path


def _is_inline_image(block):
    """引用不带内联数据，不下载、不落盘，混排时原样保留。"""
    if not isinstance(block, dict) or block.get("type") != "image":
        return False
    source = block.get("source")
    if not isinstance(source, dict) or "data" in source or "data" in block:
        return True
    kind = source.get("type")
    if kind not in ("file", "url"):
        return True
    value = source.get("file_id" if kind == "file" else "url")
    if not isinstance(value, str) or not value.strip():
        return True
    if MODE != "offload":
        return False
    # 只豁免单一、明确的引用。URL 解析器可能忽略协议名中的制表符或开头的控制字符。
    if kind == "file":
        return "url" in source or not value.isprintable() or "data:" in value.lower()
    return "file_id" in source or not re.fullmatch(r"(?ai:https?)://[^\s/?#\\][^\s\\]*", value)


def _notice(block, message):
    # 保留协议附属字段，避免将原图片、未知 MIME 或异常对象带入文本。
    meta = {key: block[key] for key in ("annotations", "_meta", "cache_control") if key in block}
    return {"type": "text", "text": f"[imgskim：{message}]", **meta}


def shrink_b64_block(block, no_resize, deadline, offload_cache=None, offload_cache_error=False):
    """串行和并发路径使用同一单块失败策略。"""
    if not _is_inline_image(block):
        return block
    try:
        return _process_image(block, no_resize, deadline, offload_cache, offload_cache_error)
    except (OSError, TypeError, ValueError):
        return _notice(block, "图片处理失败，无法落盘") if MODE == "offload" else block


def _process_image(block, no_resize, deadline, offload_cache, offload_cache_error):
    # 同时兼容 Anthropic ImageBlock(source.data) 与 MCP 原始 ImageContent(data)。
    source = block.get("source")
    anthropic = isinstance(source, dict) and source.get("type") == "base64"
    image = source if anthropic else block
    mime_key = "media_type" if anthropic else "mimeType"
    b64 = image.get("data")
    mime = image.get(mime_key)
    if MODE == "offload" and isinstance(source, dict) and "url" in source and "file_id" in source:
        return _notice(block, "图片引用冲突，无法落盘")
    if MODE == "offload" and isinstance(source, dict) and source.get("type") == "url":
        url = source.get("url")
        header, _, b64 = url.lstrip().partition(",") if isinstance(url, str) else ("", "", "")
        header = header.lower()
        if not header.startswith("data:image/") or not header.endswith(";base64") or not b64:
            return _notice(block, "图片 data URL 无效，无法落盘")
        mime = header[5:].split(";", 1)[0]
    if MODE == "offload" and isinstance(b64, str):
        # 折行不计入压缩阈值，其他非法字符仍由严格解码拒绝。
        b64 = b64.translate(_BASE64_WHITESPACE)
    if not isinstance(b64, str) or not b64:
        return _notice(block, "缺少图片数据，无法落盘") if MODE == "offload" else block

    # 未知图片格式在 shrink 模式下安全放行。
    known_mime = isinstance(mime, str) and mime.lower() in EXT_BY_MIME
    if not known_mime and MODE != "offload":
        return block

    shrink = known_mime and len(b64) >= MIN_B64_LEN and not is_env_bypassed()
    if not shrink and MODE != "offload":
        return block
    import base64

    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError:
        if MODE == "offload":
            return _notice(block, "图片 Base64 无效，无法落盘")
        return block

    result = None
    if shrink and not offload_cache_error:
        from imgskim_hook import shrink_bytes

        result = shrink_bytes(
            raw,
            mime,
            no_resize=no_resize,
            deadline=deadline,
            track_stats=MODE != "offload",
            reuse_cache=MODE != "offload",
        )
    if MODE == "offload":
        # 大小阈值和编码收益只决定是否转码，不影响落盘。
        data, out_mime = (result[0], result[1]["mime"]) if result else (raw, mime)
        saved = None if offload_cache_error else offload(data, out_mime, cache=offload_cache)
        if shrink:
            record_stats(result[1] if saved and result else {"changed": False})
        if not saved:
            return _notice(block, "图片落盘失败，请检查缓存目录权限和剩余空间")
        return _notice(block, f"图片已保存至 {saved}")
    if not result:
        return block

    data, info = result
    out_mime = info.get("mime")
    if not isinstance(out_mime, str):
        return block
    updated = {**image, mime_key: out_mime, "data": base64.b64encode(data).decode("ascii")}
    return dict(block, source=updated) if anthropic else updated


def process_blocks(blocks, no_resize, deadline):
    """按原始顺序处理块列表：多图时启用有界并发并共享总预算，每批最多清理一次缓存。"""
    offload_cache = None
    offload_cache_error = False
    clean_inline = is_truthy_env("IMGSKIM_CACHE_CLEANUP") and not is_env_bypassed()
    image_indices = [i for i, b in enumerate(blocks) if _is_inline_image(b)]
    if (MODE == "offload" or clean_inline) and image_indices:
        try:
            offload_cache = private_cache()
            # 每批 MCP 输出仅执行一次按需缓存清理。
            cleanup_cache(offload_cache)
        except OSError:
            offload_cache_error = MODE == "offload"

    if len(image_indices) <= 1 or MAX_WORKERS <= 1:
        return [shrink_b64_block(block, no_resize, deadline, offload_cache, offload_cache_error) for block in blocks]

    from concurrent.futures import ThreadPoolExecutor

    updated = list(blocks)
    workers = min(MAX_WORKERS, len(image_indices))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            idx: pool.submit(shrink_b64_block, blocks[idx], no_resize, deadline, offload_cache, offload_cache_error)
            for idx in image_indices
        }
        for idx in image_indices:
            updated[idx] = futures[idx].result()
    return updated


def main():
    deadline = time.monotonic() + HOOK_SECONDS
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if not isinstance(payload, dict):
        return

    # 基于绝对像素坐标的 computer-use 工具只转码，不缩放。
    no_resize = "computer" in str(payload.get("tool_name") or "").lower()
    response = payload.get("tool_response")
    if isinstance(response, dict):
        blocks = response.get("content")
    elif isinstance(response, list):
        blocks = response
    else:
        return
    if not isinstance(blocks, list) or not any(_is_inline_image(block) for block in blocks):
        return

    # 原生 MCP 的图片也可能直接放在列表里。Anthropic 图片的内容位于 source 内。
    native_mcp = isinstance(response, dict) or any(
        _is_inline_image(block) and "source" not in block and "data" in block and "mimeType" in block
        for block in blocks
    )
    allowed = CLAUDE_BLOCK_TYPES + MCP_BLOCK_TYPES if native_mcp else CLAUDE_BLOCK_TYPES
    # 避免把未知的类型标签写入会话。先检查整批，再转码或记账。
    for index, block in enumerate(blocks):
        if isinstance(block, dict) and block.get("type") in allowed:
            continue
        if MODE != "offload":
            return
        blocks[index] = _notice({}, "已省略无法识别的内容块")

    updated = process_blocks(blocks, no_resize, deadline)
    if updated == blocks:
        return
    result = dict(response, content=updated) if isinstance(response, dict) else updated
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    OUTPUT_KEY: result,
                }
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

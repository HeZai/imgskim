#!/usr/bin/env python3
"""Claude Code PostToolUse Hook：压缩 MCP 返回的大体积 Base64 图片为 WebP。"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

MIN_B64_LEN = int(os.environ.get("IMGSKIM_MCP_MIN_B64") or os.environ.get("CLAUDE_MCP_IMG_MIN_B64") or "180000")
MODE = (os.environ.get("IMGSKIM_MCP_MODE") or os.environ.get("CLAUDE_MCP_IMG_MODE") or "shrink").strip().lower()

MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def resolve_imgskim():
    env_bin = os.environ.get("IMGSKIM_BIN")
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    repo_bin = os.path.abspath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "bin", "imgskim"))
    if os.path.isfile(repo_bin):
        return repo_bin
    return shutil.which("imgskim") or os.path.expanduser("~/.local/bin/imgskim")


def shrink_b64_block(block, idx, no_resize, imgskim_bin):
    if not isinstance(block, dict) or block.get("type") != "image":
        return (block, False)

    # 同时兼容 Anthropic ImageBlock(source.data) 与 MCP 原始 ImageContent(data)
    if isinstance(block.get("source"), dict) and block["source"].get("type") == "base64":
        style = "anthropic"
        b64 = block["source"].get("data") or ""
        mime = block["source"].get("media_type") or "image/png"
    elif isinstance(block.get("data"), str):
        style = "mcp"
        b64 = block.get("data") or ""
        mime = block.get("mimeType") or "image/png"
    else:
        return (block, False)

    if len(b64) <= MIN_B64_LEN:
        return (block, False)

    try:
        raw = base64.b64decode(b64)
    except Exception:
        return (block, False)

    ext = MIME_TO_EXT.get(mime.lower(), ".png")
    ts = int(time.time() * 1000)
    in_path = os.path.join(tempfile.gettempdir(), "imgskim-mcp-{}-{}-{}{}".format(ts, os.getpid(), idx, ext))
    try:
        with open(in_path, "wb") as f:
            f.write(raw)
        cmd = [imgskim_bin, in_path, "--min-bytes", "100000", "--json"]
        if no_resize:
            cmd.append("--no-resize")
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=8)
        res = json.loads(out)
    except Exception:
        if os.path.exists(in_path):
            try:
                os.remove(in_path)
            except OSError:
                pass
        return (block, False)

    if os.path.exists(in_path):
        try:
            os.remove(in_path)
        except OSError:
            pass

    if not res.get("changed"):
        return (block, False)

    out_path = res["path"]
    if MODE == "offload":
        return (
            {"type": "text", "text": "[imgskim: MCP image offloaded to {}; inspect via subagent if needed]".format(out_path)},
            True,
        )

    try:
        with open(out_path, "rb") as f:
            new_b64 = base64.b64encode(f.read()).decode("ascii")
    except Exception:
        return (block, False)

    if len(new_b64) >= len(b64):
        return (block, False)

    new_mime = res.get("mime") or "image/webp"
    if style == "anthropic":
        new_block = dict(block)
        new_src = dict(block["source"])
        new_src["media_type"] = new_mime
        new_src["data"] = new_b64
        new_block["source"] = new_src
    else:
        new_block = dict(block)
        new_block["mimeType"] = new_mime
        new_block["data"] = new_b64

    return (new_block, True)


def process_blocks(blocks, no_resize, imgskim_bin):
    changed = False
    out_blocks = []
    for idx, blk in enumerate(blocks):
        new_blk, chg = shrink_b64_block(blk, idx, no_resize, imgskim_bin)
        if chg:
            changed = True
        out_blocks.append(new_blk)
    return (out_blocks, changed)


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return

    tool_name = str(payload.get("tool_name") or "").lower()
    resp = payload.get("tool_response")
    # 对基于绝对像素坐标点击的 computer-use 工具仅转码不缩放，防止坐标偏移
    no_resize = "computer" in tool_name
    imgskim_bin = resolve_imgskim()

    if isinstance(resp, list):
        new_resp, changed = process_blocks(resp, no_resize, imgskim_bin)
    elif isinstance(resp, dict) and isinstance(resp.get("content"), list):
        new_content, changed = process_blocks(resp["content"], no_resize, imgskim_bin)
        new_resp = dict(resp)
        new_resp["content"] = new_content
    else:
        return

    if not changed:
        return

    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "updatedToolOutput": new_resp,
                }
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Antigravity (AGY) PreToolUse Hook：read_file 未显式指定分辨率时，默认降档以节省视觉 Token。"""

import json
import os
import sys

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif"}
DEFAULT_MEDIUM_KEYWORDS = ("contact", "sheet", "grid", "sprite", "review", "delivery", "compare", "diff")


def parse_keywords(raw):
    return tuple(k.strip().lower() for k in raw.split(",") if k.strip())


def get_medium_keywords():
    override = os.environ.get("IMGSKIM_AGY_MEDIUM_KEYWORDS")
    base = parse_keywords(override) if override is not None else DEFAULT_MEDIUM_KEYWORDS
    extra = parse_keywords(os.environ.get("IMGSKIM_EXTRA_KEYWORDS", ""))
    return base + extra


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print('{"decision":"allow"}')
        return

    tool_call = payload.get("toolCall") or {}
    args = tool_call.get("args") or {}
    img_path = args.get("Path") or args.get("AbsolutePath") or ""
    if not isinstance(img_path, str):
        print('{"decision":"allow"}')
        return

    ext = os.path.splitext(img_path.lower())[1]
    img_opts = args.get("ImageOptions")

    # 仅在读图片且未显式指定 MediaResolution 时介入；显式传 medium/high 永远放行
    if ext in IMAGE_EXTS and not (isinstance(img_opts, dict) and img_opts.get("MediaResolution")):
        low_path = img_path.lower()
        res = "medium" if any(k in low_path for k in get_medium_keywords()) else "low"
        print(
            json.dumps(
                {
                    "decision": "allow",
                    "overwrite": {
                        "ImageOptions": {"MediaResolution": res}
                    },
                }
            )
        )
        return

    print('{"decision":"allow"}')


if __name__ == "__main__":
    main()

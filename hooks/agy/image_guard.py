#!/usr/bin/env python3
"""Antigravity (AGY) PreToolUse Hook：read_file 未显式指定分辨率时，默认降档以节省视觉 Token。"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_common import (  # noqa: E402
    DEFAULT_DETAIL_KEYWORDS,
    MIME_BY_EXT,
    bypass,
    image_paths,
    matches_keywords,
    resolve_keywords,
)


def get_medium_keywords():
    """保留 AGY 独立覆盖变量，同时复用 IMGSKIM_EXTRA_KEYWORDS。"""
    return resolve_keywords("IMGSKIM_AGY_MEDIUM_KEYWORDS", DEFAULT_DETAIL_KEYWORDS)


def _is_supported_image(path):
    """同时检查原路径与软链接目标路径的扩展名，复用共享图片格式集合。"""
    return any(os.path.splitext(p)[1] in MIME_BY_EXT for p in image_paths(path))


def main():
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        print('{"decision":"allow"}')
        return
    if not isinstance(payload, dict):
        print('{"decision":"allow"}')
        return

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        print('{"decision":"allow"}')
        return
    args = tool_call.get("args")
    if not isinstance(args, dict):
        print('{"decision":"allow"}')
        return

    img_path = args.get("Path") or args.get("AbsolutePath") or ""
    if not isinstance(img_path, str) or not img_path.strip():
        print('{"decision":"allow"}')
        return

    cwd = payload.get("cwd")
    resolved = img_path
    if not os.path.isabs(resolved) and isinstance(cwd, str) and cwd.strip():
        resolved = os.path.join(cwd, resolved)

    img_opts = args.get("ImageOptions")

    # 仅在读图片、未命中 .orig./环境变量旁路且未显式指定 MediaResolution 时介入；显式传 medium/high 永远放行。
    if (
        _is_supported_image(resolved)
        and not bypass(resolved)
        and not (isinstance(img_opts, dict) and img_opts.get("MediaResolution"))
    ):
        res = "medium" if matches_keywords(resolved, get_medium_keywords()) else "low"
        merged_opts = dict(img_opts) if isinstance(img_opts, dict) else {}
        merged_opts["MediaResolution"] = res
        print(
            json.dumps(
                {
                    "decision": "allow",
                    "overwrite": {
                        "ImageOptions": merged_opts,
                    },
                },
                ensure_ascii=False,
            )
        )
        return

    print('{"decision":"allow"}')


if __name__ == "__main__":
    main()

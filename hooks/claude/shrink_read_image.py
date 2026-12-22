#!/usr/bin/env python3
"""Claude Code PostToolUse Hook：只压缩 Read 已获准返回的图片。"""

import base64
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from imgskim_common import bypass
from imgskim_hook import shrink_bytes


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return

    # 原路径只用于匹配旁路与细节档，不从磁盘重新读取源文件。
    response = payload.get("tool_response")
    if not isinstance(response, dict) or response.get("type") != "image":
        return
    file = response.get("file")
    path = (payload.get("tool_input") or {}).get("file_path")
    if not isinstance(file, dict) or not isinstance(path, str) or not path:
        return
    path = os.path.join(payload.get("cwd") or os.getcwd(), path)
    if bypass(path):
        return

    try:
        raw = base64.b64decode(file["base64"], validate=True)
    except (KeyError, TypeError, ValueError):
        return
    result = shrink_bytes(raw, file.get("type") or "", source_path=path)
    if not result:
        return
    data, info = result
    dimensions = dict(file.get("dimensions") or {})
    dimensions.setdefault("originalWidth", info["orig_dims"][0])
    dimensions.setdefault("originalHeight", info["orig_dims"][1])
    dimensions["displayWidth"], dimensions["displayHeight"] = info["new_dims"]
    updated = dict(file, base64=base64.b64encode(data).decode("ascii"), type=info["mime"], dimensions=dimensions)
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse",
        "updatedToolOutput": dict(response, file=updated),
    }}))


if __name__ == "__main__":
    main()

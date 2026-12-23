#!/usr/bin/env python3
"""Antigravity Hook：预热生图预览，为未指定分辨率的读图设置默认档位。"""

import json
import os
import re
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
from imgskim_hook import generated_preview  # noqa: E402

_AGY_CLIENTS = ("antigravity", "antigravity-cli", "antigravity-ide")


def get_medium_keywords():
    """保留 AGY 独立覆盖变量，同时复用 IMGSKIM_EXTRA_KEYWORDS。"""
    return resolve_keywords("IMGSKIM_AGY_MEDIUM_KEYWORDS", DEFAULT_DETAIL_KEYWORDS)


def _is_supported_image(path):
    """同时检查原路径与软链接目标路径的扩展名，复用共享图片格式集合。"""
    return any(os.path.splitext(p)[1] in MIME_BY_EXT for p in image_paths(path))


def _is_generated_path(payload, path):
    """只接收本会话产物目录下直接保存的生图，排除上传附件和其他子目录。"""
    folder = payload.get("artifactDirectoryPath")
    conversation = payload.get("conversationId")
    if not isinstance(folder, str) or not isinstance(conversation, str) or not conversation:
        return False
    artifacts = Path(os.path.expanduser(folder) if folder.startswith("~/") else folder)
    if artifacts.name != conversation or artifacts.parent != path.parent.parent:
        return False
    # image-generator 子代理报告自己的产物目录，生成图片却直接写到主会话目录。
    if path.parent.name not in (conversation, payload.get("rootConversationId")):
        return False
    if not re.fullmatch(r"[a-zA-Z0-9_-]+_[0-9]{13}\.(?:png|jpe?g)", path.name):
        return False
    base = Path.home() / ".gemini"
    return any(artifacts.parent == base / client / "brain" for client in _AGY_CLIENTS)


def _warm_generated(payload, tool_call):
    if payload.get("error") or not isinstance(tool_call, dict) or tool_call.get("name") != "generate_image":
        return
    result = payload.get("result")
    args = tool_call.get("args")
    if not isinstance(result, str) or not isinstance(args, dict):
        return
    # 仅使用工具返回的保存路径，不能从 Prompt 或 ImagePaths 中选择图片。
    match = re.search(r"Generated image is saved at ([^\r\n\0]+?\.(?:png|jpe?g))\.(?:\s|$)", result)
    if match:
        path = Path(match[1])
        if _is_generated_path(payload, path) and path.stem.rsplit("_", 1)[0] == args.get("ImageName"):
            generated_preview(path, warm=True)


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
    if payload.get("hookEventName") == "PostToolUse":
        _warm_generated(payload, tool_call)
        print("{}")
        return
    if not isinstance(tool_call, dict) or tool_call.get("name", "read_file") not in ("read_file", "view_file"):
        print('{"decision":"allow"}')
        return
    args = tool_call.get("args")
    if not isinstance(args, dict):
        print('{"decision":"allow"}')
        return

    img_path = args.get("Path") or args.get("AbsolutePath") or ""
    if not isinstance(img_path, str) or not img_path.strip() or "\0" in img_path:
        print('{"decision":"allow"}')
        return

    cwd = payload.get("cwd")
    resolved = img_path
    if not os.path.isabs(resolved) and isinstance(cwd, str) and cwd.strip() and "\0" not in cwd:
        resolved = os.path.join(cwd, resolved)

    if not _is_supported_image(resolved) or bypass(resolved):
        print('{"decision":"allow"}')
        return

    img_opts = args.get("ImageOptions")
    resolution = img_opts.get("MediaResolution") if isinstance(img_opts, dict) else None
    overwrite = {}
    if not resolution:
        resolution = "medium" if matches_keywords(resolved, get_medium_keywords()) else "low"
        options = img_opts if isinstance(img_opts, dict) else {}
        overwrite["ImageOptions"] = {**options, "MediaResolution": resolution}

    # 全局 Hook 可能已设为 low，只换预览路径，保留已设置的分辨率和其余选项。
    path = Path(resolved)
    if resolution == "low" and tool_call.get("name") and _is_generated_path(payload, path):
        preview = generated_preview(path)
        if preview:
            overwrite["Path" if args.get("Path") else "AbsolutePath"] = preview["path"]

    output = {"decision": "allow"}
    if overwrite:
        output["overwrite"] = overwrite
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()

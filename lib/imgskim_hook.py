"""各端共用的进程内/子进程转码调用与内联图片压缩。"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from imgskim_common import (
    ENCODE_SECONDS,
    ENCODERS,
    EXT_BY_MIME,
    HOOK_SECONDS,
    debug_log,
    has_byte_savings,
    image_limits,
    record_stats,
)
from imgskim_core import (
    candidate_dimensions,
    detect_image_format,
    find_sips,
    read_dims,
    sips_confirms_opaque,
    slim_image,
    source_version,
)
from imgskim_metadata import preservation_reason

_REPO_BIN = Path(__file__).resolve().parents[1] / "bin" / "imgskim"


def resolve_imgskim():
    """查找外部 imgskim 可执行文件路径（供显式 IMGSKIM_BIN 或回退使用）。"""
    configured = os.environ.get("IMGSKIM_BIN")
    if configured:
        return configured
    if _REPO_BIN.is_file():
        return str(_REPO_BIN)
    return shutil.which("imgskim") or os.path.expanduser("~/.local/bin/imgskim")


def _run_external_imgskim(path, options, *, cache_root, deadline, edge, extension_hint):
    """通过外部 CLI 子进程执行压缩，保留 IMGSKIM_BIN 覆盖与超时隔离。"""
    # 旧版 CLI 可能返回收益不足的副本，在当前 Hook 验收后再统计。
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    env = dict(os.environ, _IMGSKIM_ENCODE_SECONDS=str(max(1, int(remaining - 1))), IMGSKIM_STATS="0")
    # 子进程只收到已检查的真实路径。通过私有环境变量传递后缀，不改变第三方 CLI 参数。
    env["_IMGSKIM_EXTENSION_HINT"] = extension_hint or ""
    if cache_root:
        env["IMGSKIM_CACHE_DIR"] = cache_root
    try:
        before = source_version(os.stat(path))
        executable = resolve_imgskim()
        cmd = [executable, path, "--json", *options]
        if os.name == "nt" and Path(executable).absolute() == _REPO_BIN:
            # Windows 不直接执行仓库中无扩展名的 Python 入口。
            cmd.insert(0, sys.executable)
        output = subprocess.check_output(
            cmd,
            env=env,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=remaining,
        )
        result = json.loads(output)
        if isinstance(result, dict) and result.get("changed") and isinstance(result.get("path"), str):
            orig_bytes = os.path.getsize(path)
            new_bytes = os.path.getsize(result["path"])
            if has_byte_savings(orig_bytes, new_bytes) and os.path.isfile(result["path"]):
                fmt = result.get("mime")
                if fmt not in ("image/webp", "image/jpeg", "image/png"):
                    return None
                candidate = Path(result["path"])
                if candidate.is_symlink():
                    return None
                # 可以解码 JPEG 并不能证明原图没有透明通道。
                if fmt == "image/jpeg" and detect_image_format(path) != "jpeg":
                    sips = find_sips()
                    if not sips or not sips_confirms_opaque(sips, path, deadline):
                        return None
                size = read_dims(path, deadline)
                dims = candidate_dimensions(candidate, fmt.split("/")[1], size, edge, deadline)
                if not dims or source_version(os.stat(path)) != before:
                    return None
                if "new_dims" in result and result["new_dims"] != list(dims):
                    return None
                if "orig_dims" in result and result["orig_dims"] != list(size):
                    return None
                # 外部程序可能把完整路径放在编码器名称中，统计仅使用固定名称。
                encoder = result.get("encoder")
                if encoder not in ENCODERS:
                    encoder = "external"
                return dict(result, orig_bytes=orig_bytes, new_bytes=new_bytes, encoder=encoder)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        debug_log("external_imgskim_failed", path=path, error=type(exc).__name__)
    return None


def run_imgskim(
    path,
    *options,
    max_edge=None,
    quality=None,
    min_bytes=200000,
    no_resize=False,
    cache_root=None,
    content_digest=None,
    inline_temp_dir=None,
    deadline=None,
    skip_cleanup=False,
    protected_paths=(),
    track_stats=True,
    extension_hint=None,
):
    """默认进程内复用共享编码核心；显式设置 IMGSKIM_BIN 时保留外部进程调用。"""
    now = time.monotonic()
    effective_deadline = (now + HOOK_SECONDS) if deadline is None else deadline
    remaining = effective_deadline - now
    if remaining < 1.5:
        debug_log("hook_budget_exhausted", path=path)
        return None

    # 若显式配置了 IMGSKIM_BIN 或传入原始 CLI options，则走外部子进程。
    if os.environ.get("IMGSKIM_BIN") or options:
        if preservation_reason(path, detect_image_format(path)):
            return None
        cli_opts = list(options)
        if max_edge is not None:
            cli_opts.extend(["--max-edge", str(max_edge)])
        if quality is not None:
            cli_opts.extend(["--quality", str(quality)])
        if min_bytes != 200000:
            cli_opts.extend(["--min-bytes", str(min_bytes)])
        if no_resize:
            cli_opts.append("--no-resize")
        edge = None if "--no-resize" in cli_opts else max_edge or image_limits(path)[1]
        result = _run_external_imgskim(
            path, cli_opts, cache_root=cache_root, deadline=effective_deadline, edge=edge, extension_hint=extension_hint
        )
        if track_stats:
            record_stats(result or {"changed": False})
        return result

    # 默认进程内调用，避免每次 Hook 启动额外 Python 解释器。
    encode_deadline = min(effective_deadline - 0.5, now + ENCODE_SECONDS)
    try:
        result = slim_image(
            path,
            max_edge=max_edge,
            quality=quality,
            min_bytes=min_bytes,
            no_resize=no_resize,
            deadline=encode_deadline,
            cache_dir=cache_root,
            content_digest=content_digest,
            inline_temp_dir=inline_temp_dir,
            skip_cleanup=skip_cleanup,
            protected_paths=protected_paths,
            track_stats=track_stats,
            extension_hint=extension_hint,
        )
    except (OSError, ValueError) as exc:
        debug_log("inprocess_imgskim_failed", path=path, error=type(exc).__name__)
        return None

    if isinstance(result, dict) and result.get("changed") and isinstance(result.get("path"), str):
        return result
    return None


def shrink_bytes(raw, mime, *, source_path=None, no_resize=False, deadline=None, track_stats=True, reuse_cache=True):
    """将内联图片字节写入临时私有目录并转码，返回压缩后的字节与元信息。"""
    if not isinstance(mime, str):
        return None
    ext = EXT_BY_MIME.get(mime.lower())
    if not ext:
        return None

    tier, max_edge, quality = image_limits(source_path)

    # 原始字节只写入本次临时目录。外部 CLI 及单独落盘的 MCP 图片不持久化中间副本。
    reuse_cache = reuse_cache and not os.environ.get("IMGSKIM_BIN")
    try:
        with tempfile.TemporaryDirectory(prefix="imgskim-") as work:
            # Windows 上先关闭句柄，再由图片探测和外部编码器重新打开，退出私有目录时统一清理。
            with tempfile.NamedTemporaryFile(dir=work, suffix=ext, delete=False) as source:
                source.write(raw)
            result = run_imgskim(
                source.name,
                max_edge=max_edge,
                quality=quality,
                # MCP 已按 Base64 长度筛选，不能再叠加固定的二进制门槛。
                min_bytes=200000 if source_path else 0,
                no_resize=no_resize,
                cache_root=None if reuse_cache else work,
                content_digest=hashlib.sha256(raw).digest() if reuse_cache else None,
                inline_temp_dir=Path(work) if reuse_cache else None,
                deadline=deadline,
                skip_cleanup=not source_path,
                protected_paths=(source_path,) if source_path else (),
                track_stats=False,
            )
            if result:
                data = Path(result["path"]).read_bytes()
                if has_byte_savings(len(raw), len(data)) and isinstance(result.get("mime"), str):
                    result.update(orig_bytes=len(raw), new_bytes=len(data), tier=tier)
                    if track_stats:
                        record_stats(result)
                    return data, result
    except OSError:
        pass
    if track_stats:
        record_stats({"changed": False})
    return None

"""各端共用的进程内/子进程转码调用与内联图片压缩。"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from imgskim_common import ENCODE_SECONDS, EXT_BY_MIME, bypass, debug_log, has_byte_savings, image_limits, record_stats
from imgskim_core import detect_image_format, is_static_8bit_png, slim_image

# 示例给 Hook 20 秒。多图共用一次预算，为 CLI 清理和 Hook 输出分别留出时间。
HOOK_SECONDS = ENCODE_SECONDS + 2


def resolve_imgskim():
    """查找外部 imgskim 可执行文件路径（供显式 IMGSKIM_BIN 或回退使用）。"""
    configured = os.environ.get("IMGSKIM_BIN")
    if configured:
        return configured
    repo_bin = Path(__file__).resolve().parents[1] / "bin" / "imgskim"
    if repo_bin.is_file():
        return str(repo_bin)
    return shutil.which("imgskim") or os.path.expanduser("~/.local/bin/imgskim")


def _run_external_imgskim(path, options, *, cache_root=None, remaining=HOOK_SECONDS, hash_source=False):
    """通过外部 CLI 子进程执行压缩，保留 IMGSKIM_BIN 覆盖与超时隔离。"""
    # 旧版 CLI 可能返回收益不足的副本，在当前 Hook 验收后再统计。
    env = dict(os.environ, _IMGSKIM_ENCODE_SECONDS=str(max(1, int(remaining - 1))), IMGSKIM_STATS="0")
    if hash_source:
        # 外部 imgskim 自行计算摘要，避免把调用方提供的值当作文件内容。
        env["_IMGSKIM_HASH_SOURCE"] = "1"
    if cache_root:
        env["IMGSKIM_CACHE_DIR"] = cache_root
    try:
        output = subprocess.check_output(
            [resolve_imgskim(), path, "--json", *options],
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
                # 外部程序可能把完整路径放在编码器名称中，统计仅使用固定名称。
                encoder = result.get("encoder")
                if encoder not in ("cwebp", "ffmpeg", "sips"):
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
    exact_png=False,
    hash_source=False,
    cache_root=None,
    content_digest=None,
    inline_temp_dir=None,
    deadline=None,
    skip_cleanup=False,
    protected_paths=(),
    track_stats=True,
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
        if exact_png:
            # 旧版外部 CLI 没有原尺寸、逐像素无损的编码契约。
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
        result = _run_external_imgskim(
            path, cli_opts, cache_root=cache_root, remaining=remaining, hash_source=hash_source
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
            exact_png=exact_png,
            hash_source=hash_source,
            deadline=encode_deadline,
            cache_dir=cache_root,
            content_digest=content_digest,
            inline_temp_dir=inline_temp_dir,
            skip_cleanup=skip_cleanup,
            protected_paths=protected_paths,
            track_stats=track_stats,
        )
    except (OSError, ValueError) as exc:
        debug_log("inprocess_imgskim_failed", path=path, error=type(exc).__name__)
        return None

    if isinstance(result, dict) and result.get("changed") and isinstance(result.get("path"), str):
        return result
    return None


def generated_preview(path, *, warm=False):
    """仅处理协议适配器确认的会话产物。生图后预热，读图时才记录实际采用的副本。"""
    deadline = time.monotonic() + 3.5
    try:
        if not path.is_absolute() or bypass(path) or os.path.realpath(path) != str(path):
            return None
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        fmt = detect_image_format(path)
        if fmt == "png":
            if path.suffix.lower() != ".png" or not is_static_8bit_png(path):
                return None
        elif fmt != "jpeg" or path.suffix.lower() not in (".jpg", ".jpeg"):
            return None
    except (OSError, ValueError):
        return None

    # AGY 的读图 Hook 只有 5 秒，预热和按需转码都要给原工具留出时间。
    # Codex 按最近图片编辑时会选中回看内容。PNG 预览必须与原图逐像素一致。
    result = run_imgskim(
        str(path), deadline=deadline, exact_png=fmt == "png", hash_source=True, min_bytes=0, track_stats=False
    )
    if not result:
        return None
    # PNG 可能包含透明通道，不能用 JPEG 预览替换。外部 CLI 的输出也要核对实际格式。
    preview_format = detect_image_format(result["path"])
    if preview_format != "webp" and not (fmt == "jpeg" and preview_format == "jpeg"):
        return None
    if not warm:
        record_stats(result)
    return result


def shrink_bytes(raw, mime, *, source_path=None, no_resize=False, deadline=None, track_stats=True, reuse_cache=True):
    """将内联图片字节写入临时私有目录并转码，返回压缩后的字节与元信息。"""
    if not isinstance(mime, str):
        return None
    ext = EXT_BY_MIME.get(mime.lower())
    if not ext:
        return None

    max_edge = None
    quality = None
    min_bytes = 200000
    if source_path:
        _, max_edge, quality = image_limits(source_path)
    else:
        min_bytes = 100000

    # 原始字节只写入本次临时目录。外部 CLI 及单独落盘的 MCP 图片不持久化中间副本。
    reuse_cache = reuse_cache and not os.environ.get("IMGSKIM_BIN")
    try:
        with tempfile.TemporaryDirectory(prefix="imgskim-") as work:
            with tempfile.NamedTemporaryFile(dir=work, suffix=ext) as source:
                source.write(raw)
                source.flush()
                result = run_imgskim(
                    source.name,
                    max_edge=max_edge,
                    quality=quality,
                    min_bytes=min_bytes,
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
                        result.update(orig_bytes=len(raw), new_bytes=len(data))
                        if track_stats:
                            record_stats(result)
                        return data, result
    except OSError:
        pass
    if track_stats:
        record_stats({"changed": False})
    return None

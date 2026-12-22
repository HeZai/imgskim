"""各端共用的进程内/子进程转码调用与内联图片压缩。"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from imgskim_common import ENCODE_SECONDS, EXT_BY_MIME, debug_log, has_byte_savings, image_limits, record_stats
from imgskim_core import slim_image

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


def _run_external_imgskim(path, options, *, cache_root=None, remaining=HOOK_SECONDS):
    """通过外部 CLI 子进程执行压缩，保留 IMGSKIM_BIN 覆盖与超时隔离。"""
    # 旧版 CLI 可能返回收益不足的副本，在当前 Hook 验收后再统计。
    env = dict(os.environ, _IMGSKIM_ENCODE_SECONDS=str(max(1, int(remaining - 1))), IMGSKIM_STATS="0")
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
            if has_byte_savings(orig_bytes, new_bytes):
                return dict(result, orig_bytes=orig_bytes, new_bytes=new_bytes)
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
    deadline=None,
    skip_cleanup=False,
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
        cli_opts = list(options)
        if max_edge is not None:
            cli_opts.extend(["--max-edge", str(max_edge)])
        if quality is not None:
            cli_opts.extend(["--quality", str(quality)])
        if min_bytes != 200000:
            cli_opts.extend(["--min-bytes", str(min_bytes)])
        if no_resize:
            cli_opts.append("--no-resize")
        result = _run_external_imgskim(path, cli_opts, cache_root=cache_root, remaining=remaining)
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
            skip_cleanup=skip_cleanup,
            track_stats=track_stats,
        )
    except (OSError, ValueError) as exc:
        debug_log("inprocess_imgskim_failed", path=path, error=type(exc).__name__)
        return None

    if isinstance(result, dict) and result.get("changed") and isinstance(result.get("path"), str):
        return result
    return None


def shrink_bytes(raw, mime, *, source_path=None, no_resize=False, deadline=None):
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

    # 内联图片没有可复用的源路径。输入和中间缓存随本次调用一起释放。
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
                    cache_root=work,
                    deadline=deadline,
                    skip_cleanup=True,
                    track_stats=False,
                )
                if result:
                    data = Path(result["path"]).read_bytes()
                    # 只有被采用的内联结果才计入节省量，进程内与外部编码均在此统计一次。
                    if has_byte_savings(len(raw), len(data)) and isinstance(result.get("mime"), str):
                        record_stats(dict(result, orig_bytes=len(raw), new_bytes=len(data)))
                        return data, result
    except OSError:
        pass
    record_stats({"changed": False})
    return None

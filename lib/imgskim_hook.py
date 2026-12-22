"""各端共用的 CLI 调用与内联图片转码。"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from imgskim_common import ENCODE_SECONDS, EXT_BY_MIME, image_limits

# 示例给 Hook 20 秒。多图共用一次预算，为 CLI 清理和 Hook 输出分别留出时间。
HOOK_SECONDS = ENCODE_SECONDS + 2


def resolve_imgskim():
    configured = os.environ.get("IMGSKIM_BIN")
    if configured and os.path.isfile(configured):
        return configured
    repo_bin = Path(__file__).resolve().parents[1] / "bin" / "imgskim"
    if repo_bin.is_file():
        return str(repo_bin)
    return shutil.which("imgskim") or os.path.expanduser("~/.local/bin/imgskim")


def run_imgskim(path, *options, cache_root=None, deadline=None):
    remaining = HOOK_SECONDS if deadline is None else deadline - time.monotonic()
    if remaining < 2:
        return None
    env = dict(os.environ, _IMGSKIM_ENCODE_SECONDS=str(int(remaining - 1)))
    if cache_root:
        env["IMGSKIM_CACHE_DIR"] = cache_root
    try:
        output = subprocess.check_output(
            [resolve_imgskim(), path, "--json", *options],
            env=env, stderr=subprocess.DEVNULL, text=True, timeout=remaining,
        )
        result = json.loads(output)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if isinstance(result, dict) and result.get("changed") and isinstance(result.get("path"), str):
        return result
    return None


def shrink_bytes(raw, mime, *, source_path=None, no_resize=False, deadline=None):
    ext = EXT_BY_MIME.get(mime.lower())
    if not ext:
        return None
    options = []
    if source_path:
        _, edge, quality = image_limits(source_path)
        options.extend(["--max-edge", str(edge), "--quality", str(quality)])
    else:
        options.extend(["--min-bytes", "100000"])
    if no_resize:
        options.append("--no-resize")

    # 内联图片没有可复用的源路径。输入和中间缓存随本次调用一起释放。
    try:
        with tempfile.TemporaryDirectory(prefix="imgskim-") as work:
            with tempfile.NamedTemporaryFile(dir=work, suffix=ext) as source:
                source.write(raw)
                source.flush()
                result = run_imgskim(source.name, *options, cache_root=work, deadline=deadline)
                if result:
                    data = Path(result["path"]).read_bytes()
                    if 0 < len(data) < len(raw):
                        return data, result
    except OSError:
        pass
    return None

"""CLI 和 Hook 共用的图片规则与私有缓存。"""

import os
import re
import stat
import tempfile
import time
from pathlib import Path

MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
EXT_BY_MIME = {mime: ext for ext, mime in MIME_BY_EXT.items()}
EXT_BY_MIME["image/jpg"] = ".jpg"
DEFAULT_DETAIL_KEYWORDS = ("contact", "sheet", "grid", "sprite", "review", "delivery", "compare", "diff")
ENCODE_SECONDS = 15


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def image_paths(path):
    return os.path.abspath(path).lower(), os.path.realpath(path).lower()


def bypass(path):
    return any(".orig." in os.path.basename(p) for p in image_paths(path))


def image_limits(path):
    override = os.environ.get("IMGSKIM_DETAIL_KEYWORDS")
    keys = list(DEFAULT_DETAIL_KEYWORDS) if override is None else override.split(",")
    keys.extend(os.environ.get("IMGSKIM_EXTRA_KEYWORDS", "").split(","))
    keywords = [k.strip().lower() for k in keys if k.strip()]
    if any(k in p for p in image_paths(path) for k in keywords):
        return "detail", env_int("IMGSKIM_DETAIL_MAX_EDGE", 2048), env_int("IMGSKIM_DETAIL_QUALITY", 85)
    return "normal", env_int("IMGSKIM_MAX_EDGE", 1280), env_int("IMGSKIM_QUALITY", 78)


def private_cache():
    # 自定义位置也只作为父目录，不改变已有目录的权限或接管其中的文件。
    root = Path(os.environ.get("IMGSKIM_CACHE_DIR") or tempfile.gettempdir()).absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cache = root / f"imgskim-{os.getuid()}"
    cache.mkdir(mode=0o700, exist_ok=True)
    st = cache.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError(f"不安全的缓存目录：{cache}")
    return cache


def cleanup_cache(cache, source=None):
    if os.environ.get("IMGSKIM_CACHE_CLEANUP", "").strip().lower() not in ("1", "true", "yes", "on"):
        return
    try:
        hours = int(os.environ.get("IMGSKIM_CACHE_TTL_HOURS", "24"))
        if hours <= 0:
            return
        cutoff = time.time() - hours * 3600
    except (ValueError, OverflowError):
        return

    removed = 0
    try:
        with os.scandir(cache) as entries:
            for entry in entries:
                if not re.fullmatch(r"skim-[0-9a-f]{16}\.(webp|jpg)|mcp-[0-9a-f]{32}\.[a-z]+", entry.name):
                    continue
                if Path(entry.name).suffix not in MIME_BY_EXT and not entry.name.endswith(".bin"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or st.st_mtime >= cutoff:
                        continue
                    if source is not None and os.path.samestat(st, source):
                        continue
                    os.unlink(entry.path)
                    removed += 1
                    if removed >= 50:
                        break
                except OSError:
                    continue
    except OSError:
        pass

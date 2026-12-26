"""CLI 和 Hook 共用的图片规则、私有缓存、诊断与本地统计。"""

import json
import os
import re
import stat
import sys
import threading
import time
from contextlib import contextmanager
from functools import cached_property

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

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
# 示例给 Hook 20 秒。多图共用一次预算，为 CLI 清理和 Hook 输出分别留出时间。
HOOK_SECONDS = ENCODE_SECONDS + 2
ENCODERS = ("cwebp", "sips", "ffmpeg")

# 数值型参数的安全范围约束
MAX_EDGE_RANGE = (1, 65536)
QUALITY_RANGE = (0, 100)
MIN_BYTES_RANGE = (0, 1024 * 1024 * 1024)
CACHE_TTL_RANGE = (1, 87600)
SCAN_LIMIT_DEFAULT = 256
REMOVE_LIMIT_DEFAULT = 50

# 旧环境变量到新环境变量的兼容映射
LEGACY_ENV_MAP = {
    "CLAUDE_MCP_IMG_MIN_B64": "IMGSKIM_MCP_MIN_B64",
    "CLAUDE_MCP_IMG_MODE": "IMGSKIM_MCP_MODE",
    "AGENT_FULLPAGE_ACTION": "IMGSKIM_FULLPAGE_ACTION",
}

_MANAGED_CACHE_RE = re.compile(r"skim-[0-9a-f]{16}\.(webp|jpg)|mcp-[0-9a-f]{32}\.[a-z]+")
_CLEANUP_CURSOR_NAME = ".cleanup-cursor"
_VERIFIED_NAME = ".verified-v1"
_VERIFIED_HEADER = b"imgskim-v1\n"
_VERIFIED_LOCK = threading.Lock()
_VERIFIED_LIMIT = 4096
_STATS_FILENAME = "stats.json"
_STATS_LOCK_NAME = ".stats.lock"
_STATS_LOCK = threading.Lock()


def is_truthy_env(name):
    """判断环境变量是否为开启状态。"""
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def redact_path(path):
    """只记录短摘要，文件名、查询参数和目录也可能包含敏感数据。"""
    import hashlib

    return hashlib.sha256(str(path).encode("utf-8", errors="replace")).hexdigest()[:8]


def debug_log(event, **fields):
    """在启用 IMGSKIM_DEBUG 时向 stderr 输出脱敏后的诊断日志。"""
    if not is_truthy_env("IMGSKIM_DEBUG"):
        return
    safe = {}
    for key, val in fields.items():
        if "path" in key or key in ("file", "cwd", "dir", "cache"):
            safe[key] = redact_path(val)
        else:
            safe[key] = val
    try:
        sys.stderr.write(f"[imgskim:debug] {event} {json.dumps(safe, ensure_ascii=False)}\n")
    except OSError:
        pass


def env_int(name, default, *, min_value=None, max_value=None):
    """读取整数环境变量，超界或格式无效时安全回退到默认值。"""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        debug_log("invalid_env_int", var=name, default=default)
        return default
    if min_value is not None and value < min_value:
        debug_log("env_int_below_min", var=name, min_value=min_value, default=default)
        return default
    if max_value is not None and value > max_value:
        debug_log("env_int_above_max", var=name, max_value=max_value, default=default)
        return default
    return value


def validate_int_range(value, name, *, min_value=None, max_value=None):
    """校验显式传入的整数参数范围，非法时抛出 ValueError。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"参数 {name} 必须为整数 / {name} must be an integer")
    if min_value is not None and value < min_value:
        raise ValueError(f"参数 {name} 不能小于 {min_value} / {name} must be >= {min_value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"参数 {name} 不能大于 {max_value} / {name} must be <= {max_value}")
    return value


def strip_extended_drive_prefix(path):
    """仅去掉 Windows 本地绝对盘符的扩展前缀，UNC 和其他设备路径保持不变。"""
    return path[4:] if re.match(r"^\\\\\?\\[A-Za-z]:\\", path) else path


def is_remote_or_uri(path):
    """先按字符串排除网络路径与 URI，避免规范化 UNC 路径时触发网络访问。"""
    text = strip_extended_drive_prefix(path.strip())
    if text.startswith(("//", "\\\\", "/\\", "\\/")):
        return True
    # 单字母盘符后接冒号是 Windows 本地路径。
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]+:", text))


def image_extension(path, real_path):
    """仅当目标无扩展名时，允许使用显式输入的图片后缀。"""
    return (os.path.splitext(real_path)[1] or os.path.splitext(path)[1]).lower()


def image_paths(path, *, real_path=None):
    """同时返回规范绝对路径与解析软链接后的真实路径（小写）。"""
    return os.path.abspath(path).lower(), (real_path or os.path.realpath(path)).lower()


def is_env_bypassed():
    """检查是否通过 IMGSKIM_BYPASS 环境变量启用了临时旁路。"""
    return is_truthy_env("IMGSKIM_BYPASS")


def bypass(path, *, real_path=None):
    """判断路径是否命中 .orig. 旁路规则或临时环境变量旁路。"""
    if is_env_bypassed():
        return True
    return any(".orig." in os.path.basename(p) for p in image_paths(path, real_path=real_path))


def parse_keywords(raw):
    """解析逗号分隔的关键词列表，去除空白并转小写。"""
    if not raw:
        return ()
    return tuple(k.strip().lower() for k in str(raw).split(",") if k.strip())


def resolve_keywords(override_env="IMGSKIM_DETAIL_KEYWORDS", default=DEFAULT_DETAIL_KEYWORDS):
    """合并独立覆盖关键词与 IMGSKIM_EXTRA_KEYWORDS。"""
    override = os.environ.get(override_env)
    base = parse_keywords(override) if override is not None else tuple(default)
    extra = parse_keywords(os.environ.get("IMGSKIM_EXTRA_KEYWORDS", ""))
    return base + extra


def _keyword_pattern(keyword):
    """为单个关键词构造边界正则，避免 preview 误匹配 review。"""
    prefix = "(?<![a-z])" if keyword[0].isascii() and keyword[0].isalpha() else ""
    suffix = "(?![a-z])" if keyword[-1].isascii() and keyword[-1].isalpha() else ""
    return re.compile(prefix + re.escape(keyword) + suffix)


def matches_keywords(path, keywords, *, real_path=None):
    """按词边界同时检查原路径与软链接目标路径，降低子串误匹配。"""
    if not keywords:
        return False
    paths = image_paths(path, real_path=real_path)
    patterns = [_keyword_pattern(k) for k in keywords if k]
    return any(pat.search(p) for p in paths for pat in patterns)


def has_byte_savings(original_bytes: int, candidate_bytes: int) -> bool:
    """候选文件至少节省 5% 才可采用，整数比较避免临界值舍入。"""
    return 0 < candidate_bytes * 100 <= original_bytes * 95


def image_limits(path, *, real_path=None):
    """无源路径的内联图片使用普通档，不让临时目录决定尺寸和质量。"""
    if path is not None and matches_keywords(path, resolve_keywords(), real_path=real_path):
        return (
            "detail",
            env_int("IMGSKIM_DETAIL_MAX_EDGE", 2048, min_value=MAX_EDGE_RANGE[0], max_value=MAX_EDGE_RANGE[1]),
            env_int("IMGSKIM_DETAIL_QUALITY", 85, min_value=QUALITY_RANGE[0], max_value=QUALITY_RANGE[1]),
        )
    return (
        "normal",
        env_int("IMGSKIM_MAX_EDGE", 1280, min_value=MAX_EDGE_RANGE[0], max_value=MAX_EDGE_RANGE[1]),
        env_int("IMGSKIM_QUALITY", 78, min_value=QUALITY_RANGE[0], max_value=QUALITY_RANGE[1]),
    )


def _is_posix():
    return os.name == "posix" and hasattr(os, "getuid")


def _user_tag():
    """生成当前用户的目录隔离标识，非 POSIX 环境安全降级。"""
    if _is_posix():
        return str(os.getuid())
    import getpass

    try:
        user = getpass.getuser()
    except (OSError, KeyError, ImportError):
        user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    return re.sub(r"[^a-zA-Z0-9._-]", "_", user) or "user"


def absolute_directory(value):
    """将不存在的用户主目录也按路径错误处理，避免中断 Hook 的失败回退。"""
    from pathlib import Path

    try:
        return Path(value).expanduser().absolute()
    except RuntimeError as exc:
        raise PermissionError("无法展开目录中的用户主目录") from exc


def _default_cache_root():
    """优先使用用户私有缓存根目录，避免共享临时目录冲突。"""
    from pathlib import Path

    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return absolute_directory(xdg)
    home_env = os.environ.get("HOME") or os.environ.get("USERPROFILE")
    if home_env:
        home = absolute_directory(home_env)
        if home.is_dir():
            if sys.platform == "darwin":
                return home / "Library" / "Caches"
            if os.name == "nt":
                local_app = os.environ.get("LOCALAPPDATA")
                return Path(local_app).absolute() if local_app else home / ".cache"
            return home / ".cache"
    return _temporary_root()


def _temporary_root():
    from pathlib import Path

    # 只读操作不调用会创建探测文件的 tempfile.gettempdir()。
    for name in ("TMPDIR", "TEMP", "TMP"):
        if value := os.environ.get(name):
            return Path(value).absolute()
    return Path("/tmp" if os.name == "posix" else os.environ.get("SystemRoot", "C:/Windows") + "/Temp")


def _check_cache_root(root):
    """未创建时检查最近的已有父目录，允许带粘滞位的共享临时目录。"""
    for ancestor in (root, *root.parents):
        try:
            st = ancestor.stat()
        except FileNotFoundError:
            if ancestor.is_symlink():
                raise PermissionError("缓存根目录包含失效的软链接") from None
            continue
        if not stat.S_ISDIR(st.st_mode) or not os.access(ancestor, os.W_OK | os.X_OK):
            raise PermissionError("缓存根目录不可写")
        if _is_posix() and st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
            raise PermissionError("缓存根目录允许其他用户改写")
        return
    raise PermissionError("缓存根目录不可用")


def _cache_path(cache_dir=None, *, create=False):
    configured = cache_dir if cache_dir is not None else os.environ.get("IMGSKIM_CACHE_DIR")
    name = f"imgskim-{_user_tag()}"
    try:
        root = absolute_directory(configured) if configured else _default_cache_root()
        _check_cache_root(root)
        if create:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        if configured:
            raise
        root = _temporary_root()
        _check_cache_root(root)
    target = root / name
    if create:
        # 已有受管目录不安全时停止，绝不借回退绕过归属检查。
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_private_dir(target, "缓存")
    return target


def cache_dir_path():
    """返回私有缓存目录的路径（不主动创建）。"""
    return _cache_path()


def _check_private_dir(target, purpose):
    """只检查已有目录，不跟随软链接，也不创建或更改目录。"""
    st = target.lstat()
    if not stat.S_ISDIR(st.st_mode) or (_is_posix() and (st.st_uid != os.getuid() or st.st_mode & 0o077)):
        raise PermissionError(f"不安全的{purpose}目录：{target}")
    return st


def private_cache(cache_dir=None):
    """创建并校验用户私有缓存目录，POSIX 下严格校验目录类型、属主与 0700 权限。"""
    return _cache_path(cache_dir, create=True)


def _is_managed_cache_name(name):
    if not _MANAGED_CACHE_RE.fullmatch(name):
        return False
    return name[name.rfind(".") :] in MIME_BY_EXT or name.endswith(".bin")


def _read_cleanup_cursor(cache):
    cursor_path = cache / _CLEANUP_CURSOR_NAME
    try:
        st = cursor_path.lstat()
        if not stat.S_ISREG(st.st_mode):
            return 0
        raw = cursor_path.read_text(encoding="utf-8").strip()
        offset = int(raw)
        return max(0, offset)
    except (OSError, ValueError):
        return 0


def _write_cleanup_cursor(cache, offset):
    cursor_path = cache / _CLEANUP_CURSOR_NAME
    try:
        try:
            st = cursor_path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 32:
                return False
            if not cursor_path.read_bytes().strip().isdigit():
                return False
        atomic_write(cursor_path, str(max(0, offset)).encode("ascii"))
        return True
    except OSError:
        return False


def _cache_ttl_hours(override=None):
    """仅在未配置时使用默认值，避免无效配置意外缩短保留期。"""
    name = "IMGSKIM_CACHE_TTL_HOURS"
    if override is None:
        try:
            override = int(os.environ.get(name, "24"))
        except ValueError as exc:
            raise ValueError(f"{name} 必须为整数") from exc
    else:
        name = "--ttl-hours"
    return validate_int_range(override, name, min_value=CACHE_TTL_RANGE[0], max_value=CACHE_TTL_RANGE[1])


def _input_file_ids(paths):
    """按文件身份保护整批输入，包括通过硬链接或软链接引用的缓存图片。"""
    protected = set()
    for path in paths:
        try:
            st = os.stat(path)
        except FileNotFoundError:
            continue
        except OSError:
            # 身份不完整时，不能删除或覆盖任何已有文件。
            return None
        protected.add((st.st_dev, st.st_ino))
    return protected


class BatchInputs:
    """清理和刷新按需共享本批输入的文件身份，包括无法完整确认的结果。"""

    def __init__(self, paths, *, parallel=False):
        self.paths = paths
        self._cache_identity = None
        self.lock = threading.RLock()
        self._cache_locks = {} if parallel else None
        self._verified = {}
        self._pending = {}

    def verified(self, cache, fingerprint):
        # 保留本批首次读取的快照，避免按序重跑时前面的未命中逐个挤掉后面的记录。
        with self.lock:
            if cache not in self._verified:
                self._verified[cache] = _load_verified(cache).union(self._pending.get(cache, ()))
            return fingerprint in self._verified[cache]

    def remember(self, cache, fingerprint):
        with self.lock:
            self._pending.setdefault(cache, {})[fingerprint] = None
            if cache in self._verified:
                self._verified[cache].add(fingerprint)

    def flush_verified(self):
        if self._cache_identity is None:
            return
        for cache, fingerprints in self._pending.items():
            _merge_verified(cache, fingerprints, expected_dir=self._cache_identity)

    def cache_lock(self, digest):
        if self._cache_locks is None:
            return None
        with self.lock:
            return self._cache_locks.setdefault(digest, threading.Lock())

    def cleanup_once(self, cache, source):
        # 所有工作线程都要等本批清理完成，避免刚复用的过期副本被移除。
        with self.lock:
            if self._cache_identity is None:
                self._cache_identity = _check_private_dir(cache, "缓存")
                cleanup_cache(cache, source, protected_paths=self)

    @cached_property
    def file_ids(self):
        return _input_file_ids(self.paths)


def _protected_ids(source, paths):
    if isinstance(paths, BatchInputs):
        with paths.lock:
            protected = paths.file_ids
    else:
        protected = _input_file_ids(paths)
    if protected is not None and source is not None and (source.st_dev, source.st_ino) not in protected:
        return protected | {(source.st_dev, source.st_ino)}
    return protected


def _verified_entries(index):
    """私有索引只记录最近通过解码的副本指纹。遇到同名冲突不读取或覆盖。"""
    try:
        st = index.lstat()
    except FileNotFoundError:
        return []
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_nlink != 1
        or st.st_size > len(_VERIFIED_HEADER) + _VERIFIED_LIMIT * 65
        or (_is_posix() and (st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600))
    ):
        raise PermissionError
    data = index.read_bytes()
    if not data.startswith(_VERIFIED_HEADER):
        raise ValueError
    entries = data[len(_VERIFIED_HEADER) :]
    if not re.fullmatch(b"(?:[0-9a-f]{64}\n)+", entries):
        raise ValueError
    return entries.splitlines()


def _load_verified(cache):
    try:
        return set(_verified_entries(cache / _VERIFIED_NAME))
    except (OSError, ValueError):
        return set()


def cache_verified(cache, fingerprint, batch=None):
    if batch is not None:
        return batch.verified(cache, fingerprint)
    return fingerprint in _load_verified(cache)


def remember_verified(cache, fingerprint, batch=None):
    if batch is not None:
        batch.remember(cache, fingerprint)
    else:
        _merge_verified(cache, (fingerprint,))


def _merge_verified(cache, fingerprints, *, expected_dir=None):
    # 提交前重新核验文件归属并合入最新记录。跨进程竞争最多导致下次重新解码。
    index = cache / _VERIFIED_NAME
    try:
        with _VERIFIED_LOCK:
            # 延迟写回期间，原路径可能已经指向另一个权限同样合法的目录。
            if expected_dir is not None:
                _check_cache_root(cache.parent)
                if not os.path.samestat(expected_dir, _check_private_dir(cache, "缓存")):
                    return
            entries = dict.fromkeys(_verified_entries(index))
            count = len(entries)
            entries.update(dict.fromkeys(fingerprints))
            if len(entries) > count:
                recent = list(entries)[-_VERIFIED_LIMIT:]
                if expected_dir is not None and not os.path.samestat(expected_dir, _check_private_dir(cache, "缓存")):
                    return
                atomic_write(index, _VERIFIED_HEADER + b"\n".join(recent) + b"\n")
    except (OSError, ValueError):
        pass


def cache_target(cache, digest, extension, source, protected_paths, cached_dimensions):
    """返回合格副本的路径、体积和尺寸，未命中时选择安全的发布路径。"""
    while True:
        target = cache / f"skim-{digest}{extension}"
        try:
            current = target.lstat()
        except FileNotFoundError:
            return target, 0, None
        if not stat.S_ISREG(current.st_mode):
            raise PermissionError("缓存目标必须是普通文件")
        owned = not _is_posix() or current.st_uid == os.getuid()
        private = not _is_posix() or stat.S_IMODE(current.st_mode) == 0o600
        if owned and private and has_byte_savings(source.st_size, current.st_size):
            dims = cached_dimensions(target)
            if dims:
                return target, current.st_size, dims
        # 不合格的缓存也可能是本批输入。无法排除冲突时换用稳定的备用文件名。
        protected = _protected_ids(source, protected_paths)
        if owned and protected is not None and (current.st_dev, current.st_ino) not in protected:
            return target, 0, None
        import hashlib

        digest = hashlib.sha256(digest.encode("ascii")).hexdigest()[:16]


def cleanup_cache(cache, source=None, *, protected_paths=(), max_scan=None, max_remove=REMOVE_LIMIT_DEFAULT):
    """按需清理过期缓存文件：限制单次 stat() 预算与删除上限，并通过游标保证跨次持续推进。

    注意：由于 os.scandir 无法按偏移量随机 seek，跳过 offset 项时仍需枚举前缀目录项（不调用 stat）；
    IMGSKIM_CACHE_SCAN_LIMIT / max_scan 限制的是单次对受管文件执行 stat() 检查的数量，而非目录枚举总项数。
    """
    if not is_truthy_env("IMGSKIM_CACHE_CLEANUP"):
        return 0
    try:
        cutoff = time.time() - _cache_ttl_hours() * 3600
    except ValueError:
        return 0

    protected = _protected_ids(source, protected_paths)
    if protected is None:
        return 0

    stat_limit = (
        max_scan
        if max_scan is not None
        else env_int("IMGSKIM_CACHE_SCAN_LIMIT", SCAN_LIMIT_DEFAULT, min_value=1, max_value=100000)
    )
    offset = _read_cleanup_cursor(cache)
    removed = 0
    stat_calls = 0
    seen = 0
    reached_end = True

    try:
        with os.scandir(cache) as entries:
            for entry in entries:
                # 游标只计图片候选前缀，排除不断替换的索引和游标。续扫后仍严格校验全名。
                if not entry.name.startswith(("skim-", "mcp-")):
                    continue
                seen += 1
                if seen <= offset or not _is_managed_cache_name(entry.name):
                    continue
                stat_calls += 1
                try:
                    st = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff:
                        if (st.st_dev, st.st_ino) not in protected:
                            os.unlink(entry.path)
                            removed += 1
                except OSError:
                    pass
                if removed >= max_remove or stat_calls >= stat_limit:
                    reached_end = False
                    break
    except OSError:
        return removed

    # 若游标已超出当前目录项数或本次遍历到末尾，则重置为 0；否则记录下次续扫偏移以保证持续推进。
    next_offset = 0 if reached_end else max(0, seen - removed)
    if next_offset != offset:
        _write_cleanup_cursor(cache, next_offset)
    return removed


def cache_status(cache=None):
    """统计私有缓存目录中的受管文件数量、体积与过期情况，不修改任何文件。"""
    from pathlib import Path

    info: dict = {
        "dir": None,
        "exists": False,
        "auto_cleanup": is_truthy_env("IMGSKIM_CACHE_CLEANUP"),
        "managed_files": 0,
        "managed_bytes": 0,
        "expired_files": 0,
        "expired_bytes": 0,
        "other_entries": 0,
    }
    try:
        info["ttl_hours"] = _cache_ttl_hours()
        cutoff = time.time() - info["ttl_hours"] * 3600
    except ValueError as exc:
        info.update(ttl_hours=None, ttl_error=str(exc), auto_cleanup=False)
        cutoff = None
    try:
        target = Path(cache) if cache is not None else cache_dir_path()
        info["dir"] = str(target)
        if cache is not None:
            _check_cache_root(target.parent)
        _check_private_dir(target, "缓存")
        info["exists"] = True
        with os.scandir(target) as entries:
            for entry in entries:
                if entry.name in (_CLEANUP_CURSOR_NAME, _VERIFIED_NAME, _STATS_FILENAME, _STATS_LOCK_NAME):
                    continue
                try:
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(est.st_mode) and _is_managed_cache_name(entry.name):
                    info["managed_files"] += 1
                    info["managed_bytes"] += est.st_size
                    if cutoff is not None and est.st_mtime < cutoff:
                        info["expired_files"] += 1
                        info["expired_bytes"] += est.st_size
                else:
                    info["other_entries"] += 1
    except FileNotFoundError:
        pass
    except OSError:
        info.update(exists=True if info["dir"] else None, unsafe=True)
    return info


def clean_cache_explicit(cache=None, *, all_files=False, ttl_hours=None, dry_run=False):
    """显式安全清理私有缓存中的受管文件，绝不触碰原图、无关文件、软链接或子目录。"""
    from pathlib import Path

    result: dict = {
        "dir": None,
        "removed_files": 0,
        "freed_bytes": 0,
        "remaining_files": 0,
        "failed_files": 0,
        "errors": [],
        "all_files": bool(all_files),
    }
    if dry_run:
        result.update(dry_run=True, would_remove_files=0, would_free_bytes=0)
    cutoff = time.time() - _cache_ttl_hours(ttl_hours) * 3600
    remaining = 0
    complete = True
    try:
        target = Path(cache) if cache is not None else cache_dir_path()
        result["dir"] = str(target)
        if cache is not None:
            _check_cache_root(target.parent)
        _check_private_dir(target, "缓存")
        with os.scandir(target) as entries:
            for entry in entries:
                if not _is_managed_cache_name(entry.name):
                    continue
                try:
                    est = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError:
                    result["failed_files"] += 1
                    complete = False
                    continue
                if not stat.S_ISREG(est.st_mode):
                    continue
                if all_files or est.st_mtime < cutoff:
                    if dry_run:
                        result["would_remove_files"] += 1
                        result["would_free_bytes"] += est.st_size
                    else:
                        try:
                            os.unlink(entry.path)
                        except FileNotFoundError:
                            continue
                        except OSError:
                            result["failed_files"] += 1
                        else:
                            result["removed_files"] += 1
                            result["freed_bytes"] += est.st_size
                            continue
                remaining += 1
    except FileNotFoundError:
        return result
    except OSError:
        result["errors"].append("缓存目录不安全或扫描失败")
        complete = False
    if result["failed_files"]:
        result["errors"].append("部分文件无法检查或删除")
    if complete and not dry_run and not _write_cleanup_cursor(target, 0):
        result["errors"].append("无法重置清理游标")
    result["remaining_files"] = remaining if complete else None
    return result


def stats_enabled():
    """是否开启本地聚合节省统计（默认关闭）。"""
    return is_truthy_env("IMGSKIM_STATS")


def _empty_stats():
    return {
        "enabled": stats_enabled(),
        "total_runs": 0,
        "changed_runs": 0,
        "orig_bytes": 0,
        "new_bytes": 0,
        "saved_bytes": 0,
        "by_encoder": {},
    }


def stats_dir_path():
    """返回本地聚合统计目录路径（独立于单次转码临时目录）。"""
    configured = os.environ.get("IMGSKIM_STATS_DIR")
    if configured:
        return absolute_directory(configured)
    return cache_dir_path()


def private_stats_dir():
    """创建并校验用于持久化聚合统计的私有目录。"""
    configured = os.environ.get("IMGSKIM_STATS_DIR")
    if not configured:
        return private_cache()
    target = absolute_directory(configured)
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_private_dir(target, "统计")
    return target


def unique_json_object(pairs):
    """拒绝有重复键的 JSON，避免写回配置或统计时静默丢失数据。"""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 对象包含重复键")
    return result


def _load_stats(target):
    """仅承认完整的旧版聚合结构，避免把其他程序的同名 JSON 当成统计。"""
    _check_private_dir(target.parent, "统计")
    st = target.lstat()
    conflict = "无法确认 stats.json 归属，已停止操作。请将 IMGSKIM_STATS_DIR 指向独立私有目录"
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or (_is_posix() and st.st_uid != os.getuid()):
        raise PermissionError(conflict)
    try:
        data = json.loads(target.read_text(encoding="utf-8"), object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError) as exc:
        raise PermissionError(conflict) from exc
    counters = {"total_runs", "changed_runs", "orig_bytes", "new_bytes", "saved_bytes"}
    if not isinstance(data, dict) or data.keys() != counters | {"by_encoder"}:
        raise PermissionError(conflict)
    encoders = data["by_encoder"]
    if not isinstance(encoders, dict) or not encoders.keys() <= {*ENCODERS, "external"}:
        raise PermissionError(conflict)
    if any(type(n) is not int or n < 0 for n in [*(data[k] for k in counters), *encoders.values()]):
        raise PermissionError(conflict)
    if (
        not sum(encoders.values()) <= data["changed_runs"] <= data["total_runs"]
        or data["saved_bytes"] != data["orig_bytes"] - data["new_bytes"]
    ):
        raise PermissionError(conflict)
    return data


def read_stats(cache=None):
    """读取聚合快照，目录不存在时不创建文件。"""
    from pathlib import Path

    try:
        target = (Path(cache) if cache is not None else stats_dir_path()) / _STATS_FILENAME
        return dict(_load_stats(target), enabled=stats_enabled())
    except FileNotFoundError:
        return _empty_stats()
    except OSError:
        return dict(_empty_stats(), error="统计文件冲突或不可读，请检查 IMGSKIM_STATS_DIR")


def _update_stats_unlocked(target_dir, results):
    stats_path = target_dir / _STATS_FILENAME
    try:
        data = _load_stats(stats_path)
    except FileNotFoundError:
        data = _empty_stats()
    for result in results:
        data["total_runs"] += 1
        orig_b = result.get("orig_bytes")
        new_b = result.get("new_bytes")
        if result.get("changed") and isinstance(orig_b, int) and isinstance(new_b, int):
            data["changed_runs"] += 1
            data["orig_bytes"] += max(0, orig_b)
            data["new_bytes"] += max(0, new_b)
            data["saved_bytes"] += max(0, orig_b - new_b)
            enc = result.get("encoder")
            if isinstance(enc, str) and enc:
                if enc not in ENCODERS:
                    enc = "external"
                data["by_encoder"][enc] = data["by_encoder"].get(enc, 0) + 1
    payload = {k: v for k, v in data.items() if k != "enabled"}
    atomic_write(stats_path, json.dumps(payload).encode("utf-8"))


def atomic_write(target, content):
    """在目标目录独占创建 0600 临时文件，失败时只收回本次写入。"""
    import tempfile
    from pathlib import Path

    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def _stats_lock(directory):
    """原子替换会改变统计文件的身份，更新与重置均锁定同一独立文件。"""
    _check_private_dir(directory, "统计")
    lock = directory / _STATS_LOCK_NAME
    with _STATS_LOCK:
        if lock.is_symlink():
            raise PermissionError("统计锁不安全")
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            st = os.fstat(fd)
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_size
                or st.st_nlink != 1
                or (_is_posix() and st.st_uid != os.getuid())
            ):
                raise PermissionError("统计锁不安全")
            if sys.platform == "win32":
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def record_stats(result, cache=None):
    if isinstance(result, dict):
        record_batch_stats([result], cache)


def record_batch_stats(results, cache=None):
    """每批只对聚合统计加锁和写入一次，统计冲突不影响读图。"""
    if not results or not stats_enabled():
        return
    from pathlib import Path

    try:
        directory = Path(cache) if cache is not None else private_stats_dir()
        with _stats_lock(directory):
            _update_stats_unlocked(directory, results)
    except OSError:
        print("imgskim 未记录统计，请检查统计文件归属及 IMGSKIM_STATS_DIR 权限", file=sys.stderr)


def reset_stats(cache=None, *, dry_run=False):
    """只删除已确认归属的统计文件。预览不创建目录或锁文件。"""
    from pathlib import Path

    target = (Path(cache) if cache is not None else stats_dir_path()) / _STATS_FILENAME
    try:
        # 不为缺失或归属未知的文件创建锁。取得锁后按最新快照重新判断。
        _load_stats(target)
        if not dry_run:
            with _stats_lock(target.parent):
                _load_stats(target)
                target.unlink()
        return True
    except FileNotFoundError:
        return False

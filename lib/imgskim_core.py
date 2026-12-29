"""共享图片探测、编码执行、批量处理与环境诊断核心模块。"""

import hashlib
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from functools import lru_cache
from itertools import chain
from pathlib import Path

from imgskim_common import (
    ENCODE_SECONDS,
    EXT_BY_MIME,
    LEGACY_ENV_MAP,
    MAX_EDGE_RANGE,
    MIME_BY_EXT,
    MIN_BYTES_RANGE,
    QUALITY_RANGE,
    BatchInputs,
    absolute_directory,
    bypass,
    cache_status,
    cache_target,
    cache_verified,
    cleanup_cache,
    debug_log,
    env_int,
    has_byte_savings,
    image_extension,
    image_limits,
    is_env_bypassed,
    private_cache,
    record_batch_stats,
    record_stats,
    remember_verified,
    strip_extended_drive_prefix,
    validate_int_range,
)
from imgskim_metadata import ffmpeg_png_alpha_safe, preservation_reason, read_lossy_dims

VERSION = "0.1.5"
FFMPEG_DEMUXER_BY_FORMAT = {
    "png": "png_pipe",
    "jpeg": "mjpeg",
    "webp": "webp_pipe",
    "gif": "gif",
    "bmp": "bmp_pipe",
    "tiff": "tiff_pipe",
}
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_STANDARD_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")


def find_executable(name, extra_dirs=_STANDARD_BIN_DIRS):
    """统一的可执行文件查找入口，兼容精简 PATH 环境。"""
    candidates = [shutil.which(name)]
    for directory in extra_dirs:
        candidates.append(os.path.join(directory, name))
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def find_cwebp():
    """查找 cwebp 可执行文件。"""
    return find_executable("cwebp")


@lru_cache(maxsize=4)
def _cwebp_has_tiff(executable):
    """只读取构建时生成的格式列表，帮助正文在未编入 TIFF 时也会提到 TIFF。"""
    try:
        help_text = subprocess.check_output([executable, "-longhelp"], stderr=subprocess.STDOUT, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return False
    _, marker, formats = help_text.partition(b"Supported input formats:")
    # 旧版没有格式列表时保留原有直转行为。
    return not marker or b"TIFF" in formats


def _cwebp_direct(executable, img_format):
    if img_format == "tiff":
        return _cwebp_has_tiff(executable)
    return img_format in ("png", "jpeg", "webp")


def find_sips():
    """查找 macOS 原生 sips 可执行文件。"""
    return find_executable("sips", extra_dirs=("/usr/bin",))


def find_ffmpeg():
    """查找 ffmpeg 可执行文件。"""
    return find_executable("ffmpeg")


def find_dwebp():
    return find_executable("dwebp")


class _Codecs:
    """单次调用或整个批次共享查找结果，下一次调用重新识别 PATH。"""

    def __init__(self):
        self._paths = {}
        self._lock = threading.Lock()

    def _lookup(self, find):
        # 首次查找和写入在同一把批次锁内完成，也缓存未安装的结果。
        with self._lock:
            if find not in self._paths:
                self._paths[find] = find()
            return self._paths[find]

    @property
    def sips(self):
        return self._lookup(find_sips)

    @property
    def cwebp(self):
        return self._lookup(find_cwebp)

    @property
    def ffmpeg(self):
        return self._lookup(find_ffmpeg)

    @property
    def dwebp(self):
        return self._lookup(find_dwebp)


def detect_image_format(path):
    """校验文件头魔数并返回规范图片格式名称，非真实图片返回 None。"""
    try:
        with open(path, "rb") as handle:
            head = handle.read(32)
    except OSError:
        return None
    if len(head) < 4:
        return None
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:2] == b"BM":
        return "bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return "heif"
    return None


def read_tiff_dims(f, head):
    """读取经典 TIFF 第一个图像目录中的 ImageWidth 和 ImageLength。"""
    order = "<" if head[:2] == b"II" else ">"
    f.seek(struct.unpack_from(order + "I", head, 4)[0])
    count_bytes = f.read(2)
    if len(count_bytes) < 2:
        return (0, 0)
    count = struct.unpack(order + "H", count_bytes)[0]
    dims = {}
    for _ in range(count):
        entry = f.read(12)
        if len(entry) < 12:
            break
        tag, kind, length, value = struct.unpack(order + "HHI4s", entry)
        if tag in (256, 257) and length == 1 and kind in (3, 4):
            dims[tag] = struct.unpack_from(order + ("H" if kind == 3 else "I"), value)[0]
            if len(dims) == 2:
                return dims[256], dims[257]
    return (0, 0)


def read_dims_fast(path):
    """从常见图片的文件头读取宽高，失败返回 (0, 0)。"""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            # PNG
            if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) >= 24:
                return struct.unpack(">II", head[16:24])
            if head[:4] in (b"II*\x00", b"MM\x00*") and len(head) >= 8:
                return read_tiff_dims(f, head)
            if head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 10:
                return struct.unpack_from("<HH", head, 6)
            if head[:2] == b"BM" and len(head) >= 26 and int.from_bytes(head[14:18], "little") >= 40:
                width, height = struct.unpack_from("<ii", head, 18)
                return width, abs(height)
            return read_lossy_dims(f, head)
    except (OSError, ValueError, struct.error):
        pass
    return (0, 0)


def read_dims(path, deadline, codecs=None):
    """优先从文件头读取图片尺寸，必要时回退 macOS sips。"""
    w, h = read_dims_fast(path)
    if w > 0 and h > 0:
        return (w, h)
    # 兜底调用 macOS 原生 sips 识别 HEIC/TIFF 等格式
    sips = (codecs or _Codecs()).sips
    if sips:
        remaining = deadline - time.monotonic()
        if remaining <= 0.1:
            return (0, 0)
        try:
            out = subprocess.check_output(
                [sips, "-g", "pixelWidth", "-g", "pixelHeight", path],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=min(5, remaining),
            )
            rw = rh = 0
            for line in out.splitlines():
                if "pixelWidth:" in line:
                    rw = int(line.split(":")[1].strip())
                elif "pixelHeight:" in line:
                    rh = int(line.split(":")[1].strip())
            return (rw, rh)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return (0, 0)


def run_encoder(cmd, deadline):
    """在剩余时间预算内执行外部编码器子进程。"""
    remaining = deadline - time.monotonic()
    if remaining <= 0.05:
        raise subprocess.TimeoutExpired(cmd, 0)
    subprocess.run(
        cmd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=remaining,
    )


def build_ffmpeg_command(executable, source, target, fmt, size, max_edge, quality):
    """构造受限的 FFmpeg 命令：仅允许本地文件协议与明确的图片解复用器。"""
    demuxer = FFMPEG_DEMUXER_BY_FORMAT.get(fmt)
    if not demuxer:
        raise ValueError(f"FFmpeg 不支持的受限图片格式：{fmt}")
    cmd = [
        executable,
        "-nostdin",
        "-y",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        demuxer,
        "-i",
        os.fspath(source),
    ]
    resize = max_edge is not None and all(size) and max(size) > max_edge
    if resize:
        vf = f"scale='min({max_edge},iw)':'min({max_edge},ih)':force_original_aspect_ratio=decrease"
        cmd += ["-vf", vf]
    # 部分构建默认选择动画编码器，即使只输出一帧也带 ANIM 块。
    cmd += ["-c:v", "libwebp", "-pix_fmt", "bgra", "-quality", str(quality), "-frames:v", "1", os.fspath(target)]
    return cmd


def encode(encoder, source, target, size, max_edge, quality, deadline, *, img_format=None, lossless=False):
    """调用选定编码器执行转码，并验证输出图片尺寸。"""
    name, executable = encoder
    width, height = size
    resize = max_edge is not None and all(size) and max(size) > max_edge
    if name == "cwebp":
        options = ["-z", "7"] if lossless else ["-q", str(quality), "-m", "4"]
        cmd = [executable, "-quiet", *options]
        if resize:
            cmd += ["-resize", str(max_edge), "0"] if width >= height else ["-resize", "0", str(max_edge)]
        cmd += [os.fspath(source), "-o", os.fspath(target)]
    elif name == "sips":
        cmd = [executable]
        if resize:
            cmd += ["-Z", str(max_edge)]
        cmd += [
            "-s",
            "format",
            "jpeg",
            "-s",
            "formatOptions",
            str(quality),
            os.fspath(source),
            "--out",
            os.fspath(target),
        ]
    else:
        fmt = img_format or detect_image_format(source)
        cmd = build_ffmpeg_command(executable, source, target, fmt, size, max_edge, quality)
    run_encoder(cmd, deadline)
    dims = read_dims_fast(target)
    if not all(dims):
        raise ValueError("无法识别编码结果的尺寸")
    return dims


def _select_encoder(img_format, codecs):
    """根据当前平台可用编码器与图片格式选择最优编码器。"""
    cwebp = codecs.cwebp
    if cwebp and (_cwebp_direct(cwebp, img_format) or codecs.sips):
        return ("cwebp", cwebp), None
    if codecs.sips:
        return ("sips", codecs.sips), None
    if codecs.ffmpeg:
        if img_format in FFMPEG_DEMUXER_BY_FORMAT:
            return ("ffmpeg", codecs.ffmpeg), None
        return None, "unsupported_format"
    if cwebp:
        # 存在 cwebp 但缺少 sips/ffmpeg 处理非直出格式（如 Linux 下的 GIF/BMP/HEIC）
        return None, "unsupported_format"
    return None, "no_encoder"


def sips_confirms_opaque(sips, path, deadline):
    """只有确认没有透明通道才允许转 JPEG，探测失败时保留原图。"""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    try:
        output = subprocess.check_output(
            [sips, "-g", "hasAlpha", path], text=True, stderr=subprocess.DEVNULL, timeout=min(5, remaining)
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return output.strip().rsplit("\n", 1)[-1].strip() == "hasAlpha: no"


def _prepare_output_dir(output_dir):
    """校验并创建 --output-dir，拒绝软链接目录或非目录路径。"""
    out_dir = absolute_directory(output_dir)
    for part in (*reversed(out_dir.parents), out_dir):
        if part.is_symlink():
            raise PermissionError(f"输出路径不能经过软链接：{part}")
    out_dir.mkdir(parents=True, exist_ok=True)
    if out_dir.is_symlink() or not out_dir.is_dir():
        raise PermissionError(f"无效的输出目录：{out_dir}")
    return out_dir


def _retract_copy(dst_path, created):
    """仅收回本次创建、且未被其他写入者替换或改写的副本。"""
    try:
        current = dst_path.lstat()
        if (
            os.path.samestat(current, created)
            and current.st_size == created.st_size
            and current.st_mtime_ns == created.st_mtime_ns
        ):
            dst_path.unlink()
    except OSError:
        pass


def _atomic_publish_file(src_path, dst_path):
    """以无覆盖、不跟随软链接的原子方式发布文件；若目标已存在则抛出 FileExistsError。"""
    created = src_path.stat()
    try:
        os.link(src_path, dst_path)
        return created
    except FileExistsError:
        raise
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(dst_path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as out_f:
            try:
                with open(src_path, "rb") as in_f:
                    shutil.copyfileobj(in_f, out_f)
                out_f.flush()
            finally:
                created = os.fstat(out_f.fileno())
        return created
    except OSError:
        _retract_copy(dst_path, created)
        raise


def _publish_to_output_dir(src_path, out_dir, in_path, out_ext, digest):
    """将编码结果安全发布到 --output-dir，绝不覆盖原图或任何已有文件。"""
    stem = Path(in_path).stem
    numbered = (f"-{digest[:8]}-{idx}" for idx in range(1, 1000))
    for suffix in chain(("", f"-{digest[:8]}"), numbered):
        candidate = out_dir / f"{stem}{suffix}{out_ext}"
        try:
            return candidate, _atomic_publish_file(src_path, candidate)
        except FileExistsError:
            continue
    raise FileExistsError(f"无法在输出目录中找到未占用的目标文件名：{out_dir}")


def _matches_dimensions(size, dims, edge):
    if not all(size) or not all(dims):
        return False
    if edge is None or max(size) <= edge:
        return dims == size
    # 各编码器短边取整方式不同，长边必须正好达到目标。
    return max(dims) == edge and all(abs(d * max(size) - s * edge) < max(size) for s, d in zip(size, dims))


def _select_decoder(fmt, codecs):
    """选择一次，确保缓存校验和实际解码使用相同的程序。"""
    if fmt == "webp" and codecs.dwebp:
        return "dwebp", codecs.dwebp
    if codecs.ffmpeg:
        return "ffmpeg", codecs.ffmpeg
    if codecs.sips:
        return "sips", codecs.sips
    if fmt in ("webp", "png", "jpeg") and codecs.cwebp:
        return "cwebp", codecs.cwebp
    return None


def _decodable(path, fmt, deadline, *, cache_path=None, codecs=None, batch=None):
    """仅在副本字节、解码器及验证策略均相同时复用结论。外部 CLI 的输出每次解码。"""
    if detect_image_format(path) != fmt or preservation_reason(path, fmt):
        return False
    decoder = _select_decoder(fmt, codecs or _Codecs())
    if not decoder:
        debug_log("decoder_unavailable", format=fmt)
        return False
    if cache_path is None:
        return _decode_image(path, fmt, deadline, decoder)

    version = source_version(path.stat())
    try:
        decoder_version = source_version(os.stat(decoder[1]))
    except OSError:
        return False
    policy = ("decode-v2", cache_path.name, fmt, decoder, decoder_version)
    fingerprint = hashlib.sha256(repr(policy).encode() + _source_digest(path, deadline)).hexdigest().encode()
    verified = path == cache_path and cache_verified(cache_path.parent, fingerprint, batch)
    if not verified and not _decode_image(path, fmt, deadline, decoder):
        return False
    if source_version(path.stat()) != version:
        return False
    if not verified:
        remember_verified(cache_path.parent, fingerprint, batch)
    return True


def _decode_image(path, fmt, deadline, decoder):
    name, executable = decoder
    try:
        if fmt == "jpeg":
            with open(path, "rb") as handle:
                handle.seek(-2, os.SEEK_END)
                if handle.read(2) != b"\xff\xd9":
                    return False
        if name == "dwebp":
            run_encoder([executable, "-quiet", path], deadline)
        elif name == "ffmpeg":
            run_encoder(
                [
                    executable,
                    "-nostdin",
                    "-xerror",
                    "-err_detect",
                    "explode",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    FFMPEG_DEMUXER_BY_FORMAT[fmt],
                    "-i",
                    path,
                    "-frames:v",
                    "1",
                    "-f",
                    "null",
                    "-",
                ],
                deadline,
            )
        elif name == "sips":
            with tempfile.TemporaryDirectory(dir=path.parent) as work:
                decoded = Path(work) / "decoded.png"
                run_encoder([executable, "-s", "format", "png", path, "--out", decoded], deadline)
                return read_dims_fast(decoded) == read_dims_fast(path)
        else:
            # 仅安装了 cwebp 时，让它读完像素，丢弃输出。
            run_encoder([executable, "-quiet", "-resize", "1", "1", path], deadline)
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def candidate_dimensions(path, fmt, size, edge, deadline, *, cached=False, codecs=None, batch=None):
    """缓存命中和外部 CLI 返回值都必须符合尺寸策略，并能完整解码。"""
    dims = read_dims_fast(path)
    if _matches_dimensions(size, dims, edge) and _decodable(
        path, fmt, deadline, cache_path=path if cached else None, codecs=codecs, batch=batch
    ):
        return dims
    return None


def source_version(st):
    """记录影响源文件身份或内容的元数据，忽略读取本身引起的 atime 变化。"""
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _source_digest(path, deadline):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            if time.monotonic() >= deadline:
                raise TimeoutError
            digest.update(chunk)
    return digest.digest()


def slim_image(
    in_path,
    max_edge=None,
    quality=None,
    min_bytes=200000,
    no_resize=False,
    *,
    deadline=None,
    dry_run=False,
    output_dir=None,
    cache_dir=None,
    content_digest=None,
    inline_temp_dir=None,
    skip_cleanup=False,
    protected_paths=(),
    track_stats=True,
    extension_hint=None,
    codecs=None,
):
    """压缩单张图片到私有缓存或指定安全输出目录，原文件零改动。"""
    validate_int_range(max_edge, "max_edge", min_value=MAX_EDGE_RANGE[0], max_value=MAX_EDGE_RANGE[1])
    validate_int_range(quality, "quality", min_value=QUALITY_RANGE[0], max_value=QUALITY_RANGE[1])
    validate_int_range(min_bytes, "min_bytes", min_value=MIN_BYTES_RANGE[0], max_value=MIN_BYTES_RANGE[1])

    real_in = os.path.realpath(in_path)
    ext = image_extension(in_path, real_in) or extension_hint or ""
    mime = MIME_BY_EXT.get(ext, "application/octet-stream")
    original = {}

    def unchanged(reason, **extra):
        res = {"changed": False, "path": in_path, "mime": mime, "reason": reason, **original, **extra}
        debug_log("slim_unchanged", path=in_path, reason=reason)
        if not dry_run and track_stats:
            record_stats(res)
        return res

    if not os.path.isfile(real_in):
        return unchanged("missing")
    if ext not in MIME_BY_EXT:
        return unchanged("not_image")
    if is_env_bypassed():
        return unchanged("env_bypass")
    if bypass(in_path, real_path=real_in):
        return unchanged("orig_bypass")

    tier, default_edge, default_quality = image_limits(in_path, real_path=real_in)
    if max_edge is None:
        max_edge = default_edge
    if quality is None:
        quality = default_quality

    if deadline is None:
        budget = min(
            ENCODE_SECONDS,
            env_int("_IMGSKIM_ENCODE_SECONDS", ENCODE_SECONDS, min_value=1, max_value=300),
        )
        deadline = time.monotonic() + budget
    elif deadline <= time.monotonic():
        return unchanged("timeout")

    try:
        st = os.stat(real_in)
    except OSError:
        return unchanged("missing")
    if not stat.S_ISREG(st.st_mode):
        return unchanged("not_image")

    img_format = detect_image_format(real_in)
    if img_format is None:
        return unchanged("invalid_image")
    if img_format != "heif" or ext != ".heic":
        mime = f"image/{img_format}"
    codecs = codecs or _Codecs()
    size = read_dims(real_in, deadline, codecs)
    original = {"orig_bytes": st.st_size, "new_bytes": st.st_size, "orig_dims": size, "new_dims": size}

    if reason := preservation_reason(real_in, img_format):
        return unchanged(reason)

    if st.st_size <= min_bytes and img_format in ("webp", "jpeg"):
        if no_resize or (all(size) and max(size) <= max_edge):
            return unchanged("already_small")

    encoder, err_reason = _select_encoder(img_format, codecs)
    if not encoder:
        return unchanged(err_reason)
    needs_alpha = (
        encoder[0] == "sips" and img_format != "jpeg" and not sips_confirms_opaque(encoder[1], real_in, deadline)
    )
    if needs_alpha:
        ffmpeg = codecs.ffmpeg
        if not ffmpeg or img_format not in FFMPEG_DEMUXER_BY_FORMAT:
            return unchanged("transparency")
        encoder = ("ffmpeg", ffmpeg)
    if encoder[0] == "ffmpeg" and img_format == "png" and not ffmpeg_png_alpha_safe(real_in):
        return unchanged("transparency")

    out_ext = ".jpg" if encoder[0] == "sips" else ".webp"

    def encoding_blocker():
        # 已有合格副本只需解码。预览和实际编码才检查当前 FFmpeg 构建能否写入 WebP。
        if encoder[0] == "ffmpeg" and not _ffmpeg_can_encode_webp(encoder[1], deadline):
            if deadline - time.monotonic() <= 0.05:
                return "timeout"
            return "transparency" if needs_alpha else "no_encoder"
        return None

    if dry_run:
        if reason := encoding_blocker():
            return unchanged(reason)
        return {
            "changed": False,
            "dry_run": True,
            "would_encode": True,
            "path": in_path,
            "mime": MIME_BY_EXT[out_ext],
            "encoder": encoder[0],
            "tier": tier,
            "max_edge": max_edge,
            "quality": quality,
            **original,
        }

    # 以内容区分同名等长换图。内联输入复用已授权字节的摘要，不读取原路径。
    inline = content_digest is not None
    try:
        if not inline:
            content_digest = _source_digest(real_in, deadline)
    except TimeoutError:
        return unchanged("timeout")
    except OSError:
        return unchanged("source_changed")

    def source_unchanged():
        if inline:
            return True
        try:
            return source_version(os.stat(in_path)) == source_version(st)
        except OSError:
            return False

    key = (EXT_BY_MIME[mime] if inline else real_in, content_digest, max_edge, quality, no_resize, encoder, out_ext)
    if img_format == "heif":
        # 旧版 sips 预解码未核验中间 PNG 的方向，旧副本无法补验。
        key += ("heif-orientation-v1",)
    digest = hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:16]
    batch = protected_paths if isinstance(protected_paths, BatchInputs) else None

    edge = None if no_resize else max_edge
    output_format = "jpeg" if out_ext == ".jpg" else "webp"

    def cached_dimensions(path):
        return candidate_dimensions(path, output_format, size, edge, deadline, cached=True, codecs=codecs, batch=batch)

    published = None
    # 同一批次的别名可能命中同一键。等待前一项完成发布或撤回后，再重新判断缓存。
    guard = batch.cache_lock(digest) if batch is not None else None
    if guard is not None and not guard.acquire(timeout=max(0, deadline - time.monotonic())):
        return unchanged("timeout")
    try:
        out_dir = _prepare_output_dir(output_dir) if output_dir is not None else None
        if out_dir is None:
            try:
                cache = private_cache(cache_dir=cache_dir)
                if not skip_cleanup:
                    if batch is not None:
                        batch.cleanup_once(cache, st)
                    else:
                        cleanup_cache(cache, st, protected_paths=protected_paths)
                out_path, new_bytes, dims = cache_target(cache, digest, out_ext, st, protected_paths, cached_dimensions)
                work_dir = None if new_bytes else tempfile.TemporaryDirectory(dir=cache)
            except OSError:
                if inline_temp_dir is None:
                    raise
                # 只回退到 Hook 提供的私有临时目录，沿用本次编码预算。
                out_dir = inline_temp_dir
        if out_dir is not None:
            out_path = None
            work_dir = tempfile.TemporaryDirectory(dir=out_dir)

        if work_dir is not None:
            with work_dir as work:
                if reason := encoding_blocker():
                    return unchanged(reason)
                source = real_in
                if encoder[0] == "cwebp" and not _cwebp_direct(encoder[1], img_format):
                    source = Path(work) / "source.png"
                    run_encoder([codecs.sips, "-s", "format", "png", real_in, "--out", os.fspath(source)], deadline)
                    if reason := preservation_reason(source, "png"):
                        return unchanged(reason)
                    size = read_dims_fast(source)
                target = Path(work) / ("result" + out_ext)
                dims = encode(encoder, source, target, size, edge, quality, deadline, img_format=img_format)
                if not all(size):
                    # 文件头和系统工具都无法识别尺寸时，用首次未缩放的输出测量。
                    size = dims
                    if not no_resize and max(size) > max_edge:
                        dims = encode(encoder, source, target, size, edge, quality, deadline, img_format=img_format)
                if not _matches_dimensions(size, dims, edge):
                    return unchanged("encode_failed")
                new_bytes = target.stat().st_size
                if img_format == "png" and encoder[0] == "cwebp" and not has_byte_savings(st.st_size, new_bytes):
                    # 复用原截止时间与缩放参数，从原图重试，绝不转码有损副本。
                    retry_dims = encode(encoder, real_in, target, size, edge, quality, deadline, lossless=True)
                    if retry_dims != dims:
                        return unchanged("encode_failed")
                    new_bytes = target.stat().st_size
                if not has_byte_savings(st.st_size, new_bytes):
                    return unchanged("no_gain")
                if not _decodable(target, output_format, deadline, cache_path=out_path, codecs=codecs, batch=batch):
                    return unchanged("encode_failed")
                target.chmod(0o600)
                if not source_unchanged():
                    return unchanged("source_changed")
                if out_path is not None:
                    try:
                        published = target.stat()
                        os.replace(target, out_path)
                    except OSError:
                        if inline_temp_dir is None:
                            raise
                        # 发布时才发现缓存不可写，直接使用已编码的副本。
                        out_dir = inline_temp_dir
                if out_dir is not None:
                    out_path, published = _publish_to_output_dir(target, out_dir, in_path, out_ext, digest)
        if not source_unchanged():
            if published is not None:
                _retract_copy(out_path, published)
            return unchanged("source_changed")
    except PermissionError:
        return unchanged("unsafe_output" if output_dir is not None else "unsafe_cache")
    except (TimeoutError, subprocess.TimeoutExpired):
        return unchanged("timeout")
    except (OSError, ValueError, subprocess.SubprocessError):
        return unchanged("encode_failed")
    finally:
        if guard is not None:
            guard.release()

    res = {
        "changed": True,
        "path": str(out_path),
        "mime": MIME_BY_EXT[out_ext],
        "encoder": encoder[0],
        "orig_bytes": st.st_size,
        "new_bytes": new_bytes,
        "orig_dims": size,
        "new_dims": dims,
        "tier": tier,
    }
    debug_log("slim_changed", path=in_path, encoder=encoder[0], orig_bytes=st.st_size, new_bytes=new_bytes)
    if track_stats:
        record_stats(res)
    return res


def _directory_key(path):
    """只用于目录比较，保留用户输入的路径和输出目录的软链接检查。"""
    return Path(strip_extended_drive_prefix(os.path.realpath(path)))


def collect_image_inputs(paths, *, recursive=False, output_dir=None):
    """按参数顺序展开图片，递归时跳过输出子树，显式文件不受影响。"""
    output = _directory_key(os.path.expanduser(output_dir)) if recursive and output_dir is not None else None
    collected = []
    for item in paths:
        p = Path(item)
        directory = p.is_dir()
        excluded = None
        if directory and output is not None:
            # 目录别名也要先检查，但不改变遍历时的软链接规则。
            source = _directory_key(p)
            if output == source:
                raise ValueError(
                    "输出目录不能与递归输入目录相同 / --output-dir must differ from each recursive input directory"
                )
            if output.is_relative_to(source):
                excluded = p / output.relative_to(source)
        if directory and not p.is_symlink():
            if recursive:
                for root, dirs, files in os.walk(p, followlinks=False):
                    if excluded is not None and Path(root) == excluded.parent:
                        dirs[:] = [name for name in dirs if Path(root) / name != excluded]
                    dirs.sort()
                    for name in sorted(files):
                        if os.path.splitext(name)[1].lower() in MIME_BY_EXT:
                            candidate = Path(root) / name
                            if not candidate.is_symlink():
                                collected.append(str(candidate))
            else:
                with os.scandir(p) as entries:
                    collected.extend(
                        sorted(
                            str(p / entry.name)
                            for entry in entries
                            if os.path.splitext(entry.name)[1].lower() in MIME_BY_EXT
                            and entry.is_file(follow_symlinks=False)
                        )
                    )
        else:
            collected.append(str(item))
    return collected


def batch_slim_images(
    paths,
    *,
    max_edge=None,
    quality=None,
    min_bytes=200000,
    no_resize=False,
    recursive=False,
    jobs=1,
    dry_run=False,
    output_dir=None,
):
    """批量处理多个文件或目录，每批最多触发一次缓存清理。"""
    validate_int_range(jobs, "jobs", min_value=1, max_value=4)
    files = collect_image_inputs(paths, recursive=recursive, output_dir=output_dir)
    parallel = jobs > 1 and len(files) > 1 and not dry_run and output_dir is None
    protected = BatchInputs(files, parallel=parallel)
    codecs = _Codecs()

    def process(file_path):
        return slim_image(
            file_path,
            max_edge=max_edge,
            quality=quality,
            min_bytes=min_bytes,
            no_resize=no_resize,
            dry_run=dry_run,
            output_dir=output_dir,
            protected_paths=protected,
            track_stats=False,
            codecs=codecs,
        )

    results = _parallel_images(files, process, jobs) if parallel else [process(path) for path in files]
    if not dry_run:
        protected.flush_verified()
        record_batch_stats(results)
    return results


def _parallel_images(files, process, jobs):
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    # 最多保留 jobs 个已提交任务，完成一个再补一个，按原索引写回。
    results = [None] * len(files)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {}
        index = 0
        while index < len(files) or pending:
            while index < len(files) and len(pending) < jobs:
                pending[pool.submit(process, files[index])] = index
                index += 1
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                results[pending.pop(future)] = future.result()
    return results


def _ffmpeg_can_encode_webp(executable, deadline=None):
    """自检与编码共用试编码结果，替换可执行文件后重新探测。"""
    try:
        version = source_version(os.stat(executable))
        timeout = 3 if deadline is None else min(3, deadline - time.monotonic())
        return timeout > 0.05 and _probe_ffmpeg_webp(executable, version, timeout)
    except (OSError, subprocess.TimeoutExpired):
        # 临时错误或预算不足不能影响后续任务。
        return False


@lru_cache(maxsize=4)
def _probe_ffmpeg_webp(executable, version, timeout):
    """通过管道试编码一帧 2×2 RGB 图，不读写用户文件。"""
    cmd = [
        executable,
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        "2x2",
        "-i",
        "pipe:0",
        "-c:v",
        "libwebp",
        "-pix_fmt",
        "bgra",
        "-quality",
        "78",
        "-frames:v",
        "1",
        "-f",
        "webp",
        "pipe:1",
    ]
    try:
        output = subprocess.check_output(cmd, input=bytes(12), stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.CalledProcessError:
        return False
    return output[:4] == b"RIFF" and output[8:12] == b"WEBP"


def run_doctor(repo_root=None):
    """检查 Python 版本、编码器、缓存目录、Hook 权限与环境变量配置。"""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[1]
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 9)

    cwebp = find_cwebp()
    sips = find_sips()
    ffmpeg = find_ffmpeg()
    ffmpeg_ok = bool(ffmpeg) and _ffmpeg_can_encode_webp(ffmpeg)

    encoders = {
        "cwebp": {
            "available": bool(cwebp),
            "path": cwebp,
            "formats": sorted(
                ext for ext, mime in MIME_BY_EXT.items() if cwebp and _cwebp_direct(cwebp, mime.split("/")[1])
            ),
        },
        "sips": {"available": bool(sips), "path": sips, "formats": sorted(MIME_BY_EXT.keys())},
        "ffmpeg": {
            "available": ffmpeg_ok,
            "path": ffmpeg,
            "formats": [f".{k}" for k in sorted(FFMPEG_DEMUXER_BY_FORMAT)] if ffmpeg_ok else [],
        },
    }

    cache_info = cache_status()
    warnings = []
    if not py_ok:
        warnings.append("Python 版本低于 3.9 / Python version is below 3.9")
    has_encoder = any(info["available"] for info in encoders.values())
    if ffmpeg and not ffmpeg_ok:
        warnings.append("FFmpeg 未通过 WebP 试编码，请检查构建选项")
    if os.environ.get("IMGSKIM_BIN") and not (cwebp or sips or ffmpeg):
        if find_dwebp():
            warnings.append("仅能解码 IMGSKIM_BIN 返回的 WebP，JPEG 和 PNG 将保留原图")
        else:
            warnings.append("无法解码验证 IMGSKIM_BIN 的输出，Hook 将保留原图。请在本机安装 webp 或 FFmpeg")
    if not has_encoder:
        warnings.append("未找到可用编码器（cwebp/sips/ffmpeg） / No encoder found (cwebp/sips/ffmpeg)")
    elif not cwebp and not sips:
        warnings.append(
            "仅检测到 ffmpeg：HEIC/HEIF 在 Linux 上不受支持，建议安装 cwebp / Only ffmpeg detected; install cwebp"
        )
    if cache_info.get("unsafe"):
        warnings.append("缓存目录类型、权限或属主不安全")

    env_issues = []
    if cache_info.get("ttl_error"):
        env_issues.append(cache_info["ttl_error"])
    int_checks = (
        ("IMGSKIM_MAX_EDGE", MAX_EDGE_RANGE),
        ("IMGSKIM_DETAIL_MAX_EDGE", MAX_EDGE_RANGE),
        ("IMGSKIM_QUALITY", QUALITY_RANGE),
        ("IMGSKIM_DETAIL_QUALITY", QUALITY_RANGE),
        ("IMGSKIM_MCP_MIN_B64", MIN_BYTES_RANGE),
    )
    for var, (low, high) in int_checks:
        raw = os.environ.get(var)
        if raw is not None and raw.strip():
            try:
                val = int(raw.strip())
                if val < low or val > high:
                    env_issues.append(f"{var} 超出范围 [{low}, {high}] / out of range [{low}, {high}]")
            except ValueError:
                env_issues.append(f"{var} 非整数 / not an integer")

    deprecated_env = []
    for old_var, new_var in LEGACY_ENV_MAP.items():
        if os.environ.get(old_var) is not None:
            deprecated_env.append(f"{old_var} -> {new_var}")

    hooks = [
        "bin/imgskim",
        "hooks/codex/shrink_view_image.py",
        "hooks/claude/shrink_read_image.py",
        "hooks/claude/shrink_mcp_image.py",
        "hooks/shared/guard_fullpage.py",
        "hooks/agy/image_guard.py",
    ]
    hook_checks = {}
    hooks_ok = True
    for rel in hooks:
        full = root / rel
        exists = full.is_file()
        executable = exists and os.access(full, os.X_OK)
        hook_checks[rel] = {"exists": exists, "executable": executable}
        if not executable:
            hooks_ok = False
            warnings.append(f"脚本{'不可执行' if exists else '缺失'}：{rel}")

    ok = py_ok and has_encoder and hooks_ok and not cache_info.get("unsafe") and not env_issues
    return {
        "ok": ok,
        "version": VERSION,
        "platform": sys.platform,
        "python": {"version": py_ver, "ok": py_ok},
        "encoders": encoders,
        "cache": cache_info,
        "hooks": hook_checks,
        "env_issues": env_issues,
        "deprecated_env": deprecated_env,
        "warnings": warnings,
    }

"""在交给静态编码器前检查可能丢失的显示信息。"""

import struct


def read_lossy_dims(f, head):
    """从 WebP 或 JPEG 头读取像素尺寸。流可只含文件前缀，无法判断时交给完整处理流程。"""
    # WebP
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP" and len(head) >= 30:
        chunk = head[12:16]
        if chunk == b"VP8X":
            w = 1 + int.from_bytes(head[24:27], "little")
            h = 1 + int.from_bytes(head[27:30], "little")
            return (w, h)
        if chunk == b"VP8 " and head[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", head[26:30])
            return (w & 0x3FFF, h & 0x3FFF)
        if chunk == b"VP8L" and head[20:21] == b"\x2f":
            bits = struct.unpack("<I", head[21:25])[0]
            return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    # JPEG
    if head[:2] == b"\xff\xd8":
        f.seek(2)
        while True:
            marker_prefix = f.read(1)
            if not marker_prefix:
                break
            if marker_prefix != b"\xff":
                continue
            marker = f.read(1)
            while marker == b"\xff":
                marker = f.read(1)
            if not marker:
                break
            m = marker[0]
            if m in (0xD8, 0xD9, 0x01) or (0xD0 <= m <= 0xD7):
                continue
            seg_len_b = f.read(2)
            if len(seg_len_b) < 2:
                break
            seg_len = struct.unpack(">H", seg_len_b)[0]
            if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                sof = f.read(5)
                if len(sof) == 5:
                    h, w = struct.unpack(">HH", sof[1:5])
                    return (w, h)
                break
            f.seek(max(0, seg_len - 2), 1)
    return (0, 0)


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise EOFError
    return data


def _tiff(stream, length=None):
    """读取 TIFF 主目录。内嵌 EXIF 的偏移相对 TIFF 起点，不能越过当前块。"""
    base = stream.tell()
    if length is not None and length < 8:
        return "exif_orientation"
    order = {b"II*\0": "<", b"MM\0*": ">"}.get(_read(stream, 4))
    if order is None:
        return "exif_orientation"
    start = struct.unpack(order + "I", _read(stream, 4))[0]
    if start < 8 or (length is not None and start + 2 > length):
        return "exif_orientation"
    stream.seek(base + start)
    count = struct.unpack(order + "H", _read(stream, 2))[0]
    if length is not None and start + 2 + 12 * count + 4 > length:
        return "exif_orientation"
    for _ in range(count):
        tag, kind, entries, value = struct.unpack(order + "HHIH2x", _read(stream, 12))
        if tag == 0x0112 and (kind, entries, value) != (3, 1, 1):
            return "exif_orientation"
    # 独立 TIFF 的后续目录表示多页。内嵌 EXIF 可用它存放缩略图。
    if _read(stream, 4) != bytes(4) and length is None:
        return "animated"
    return None


def _default_exif(stream, size):
    """WebP 可能带有与 JPEG 相同的 Exif 前缀，PNG 通常直接存储 TIFF。"""
    if size >= 6 and _read(stream, 6) == b"Exif\0\0":
        size -= 6
    elif size >= 6:
        stream.seek(-6, 1)
    return _tiff(stream, size) is None


def _jpeg_is_upright(stream):
    stream.seek(2)
    while _read(stream, 1) == b"\xff":
        marker = _read(stream, 1)
        while marker == b"\xff":
            marker = _read(stream, 1)
        if marker == b"\xda":
            return True
        size = int.from_bytes(_read(stream, 2), "big") - 2
        if size < 0:
            return False
        end = stream.tell() + size
        if marker == b"\xe1" and size >= 4 and _read(stream, 4) == b"Exif":
            if size < 6 or _read(stream, 2) != b"\0\0" or _tiff(stream, size - 6):
                return False
        stream.seek(end)
    return False


def _gif(stream):
    """按颜色表和数据子块跳转，压缩数据里的分隔符不代表新帧。"""

    def skip_palette(flags):
        if flags & 0x80:
            stream.seek(3 * (2 << (flags & 7)), 1)

    skip_palette(_read(stream, 13)[10])
    seen = False
    while True:
        marker = _read(stream, 1)
        if marker == b";":
            return None if seen else "invalid_animation"
        if marker == b",":
            if seen:
                return "animated"
            seen = True
            skip_palette(_read(stream, 9)[8])
            _read(stream, 1)
        elif marker == b"!":
            _read(stream, 1)
        else:
            return "invalid_animation"
        while size := _read(stream, 1)[0]:
            _read(stream, size)


def _png_chunks(stream):
    stream.seek(8)
    while True:
        size, kind = struct.unpack(">I4s", _read(stream, 8))
        next_chunk = stream.tell() + size + 4
        yield kind, size
        stream.seek(next_chunk)


def _png(stream):
    for kind, size in _png_chunks(stream):
        if kind in (b"acTL", b"fcTL", b"fdAT"):
            return "animated"
        if kind == b"IEND":
            _read(stream, 4)
            return None if not size else "invalid_animation"
        if kind == b"eXIf" and not _default_exif(stream, size):
            return "exif_orientation"


def ffmpeg_png_alpha_safe(path):
    """低位深灰度 PNG 的透明色可能在 FFmpeg 解码阶段丢失，转为 BGRA 无法恢复。"""
    try:
        with open(path, "rb") as stream:
            stream.seek(24)
            depth, color = _read(stream, 2)
            if depth >= 8 or color != 0:
                return True
            for kind, _ in _png_chunks(stream):
                if kind == b"tRNS":
                    return False
                if kind == b"IEND":
                    return True
    except (OSError, EOFError):
        return False


def _webp(stream):
    end = int.from_bytes(_read(stream, 12)[4:8], "little") + 8
    if stream.seek(0, 2) < end:
        return "invalid_animation"
    stream.seek(12)
    seen = False
    expects_exif = seen_exif = False
    while stream.tell() < end:
        kind, size = struct.unpack("<4sI", _read(stream, 8))
        next_chunk = stream.tell() + size + (size & 1)
        if kind in (b"ANIM", b"ANMF"):
            return "animated"
        if kind == b"VP8X":
            if size != 10:
                return "invalid_animation"
            flags = _read(stream, 1)[0]
            if flags & 2:
                return "animated"
            expects_exif = bool(flags & 8)
        if kind == b"EXIF":
            if not _default_exif(stream, size):
                return "exif_orientation"
            seen_exif = True
        if kind in (b"VP8 ", b"VP8L"):
            if seen:
                return "animated"
            seen = True
        stream.seek(next_chunk)
    if expects_exif and not seen_exif:
        return "exif_orientation"
    return None if seen and stream.tell() == end else "invalid_animation"


def _boxes(stream, end):
    """仅在父盒边界内遍历，跳过像素数据，避免把压缩内容误认成属性。"""
    while stream.tell() < end:
        start = stream.tell()
        size, kind = struct.unpack(">I4s", _read(stream, 8))
        if size == 1:
            stop = start + struct.unpack(">Q", _read(stream, 8))[0]
        else:
            stop = start + size if size else end
        if not stream.tell() <= stop <= end:
            raise EOFError
        yield kind, stop
        stream.seek(stop)


def _heif_orientation(stream, end):
    # 同一容器的多张图片可以共用属性。只要存在非默认方向，就保守保留原图。
    for prop, bound in _boxes(stream, end):
        if prop != b"ipco":
            continue
        for key, last in _boxes(stream, bound):
            if key == b"imir" or (key == b"irot" and (last - stream.tell() != 1 or _read(stream, 1) != b"\0")):
                return "exif_orientation"
    return None


def _heif(stream):
    end = stream.seek(0, 2)
    stream.seek(0)
    has_meta = False
    for kind, stop in _boxes(stream, end):
        if kind == b"moov":
            return "animated"
        if kind == b"ftyp":
            size = stop - stream.tell()
            if size < 8 or size % 4 or size > 4096:
                return "invalid_animation"
            brands = _read(stream, size)
            sequences = (b"msf1", b"hevc", b"hevx", b"hevm", b"hevs", b"avis")
            if any(brands[i : i + 4] in sequences for i in range(0, size, 4) if i != 4):
                return "animated"
        if kind != b"meta":
            continue
        has_meta = True
        if _read(stream, 4) != bytes(4) or stream.tell() > stop:
            return "invalid_animation"
        for child, limit in _boxes(stream, stop):
            if child == b"iprp" and (reason := _heif_orientation(stream, limit)):
                return reason
    return None if has_meta else "unsupported_format"


def preservation_reason(path, fmt):
    """损坏的控制信息无法确认显示效果，保留原始输入。"""
    inspect = {"gif": _gif, "png": _png, "webp": _webp, "tiff": _tiff, "heif": _heif}.get(fmt)
    if inspect:
        try:
            with open(path, "rb") as stream:
                return inspect(stream)
        except (OSError, EOFError):
            return "invalid_animation"
    if fmt == "jpeg":
        try:
            with open(path, "rb") as stream:
                if _jpeg_is_upright(stream):
                    return None
        except (OSError, EOFError, struct.error):
            pass
        return "exif_orientation"
    return None

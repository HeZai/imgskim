"""在交给静态编码器前检查可能丢失的显示信息。"""

import struct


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


def _png(stream):
    stream.seek(8)
    while True:
        size, kind = struct.unpack(">I4s", _read(stream, 8))
        if kind in (b"acTL", b"fcTL", b"fdAT"):
            return "animated"
        if kind == b"IEND":
            _read(stream, 4)
            return None if not size else "invalid_animation"
        next_chunk = stream.tell() + size + 4
        if kind == b"eXIf" and not _default_exif(stream, size):
            return "exif_orientation"
        stream.seek(next_chunk)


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


def preservation_reason(path, fmt):
    """损坏的控制信息无法确认显示效果，保留原始输入。"""
    inspect = {"gif": _gif, "png": _png, "webp": _webp, "tiff": _tiff}.get(fmt)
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

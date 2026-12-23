"""在交给静态编码器前检查可能丢失的显示信息。"""

import struct


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise EOFError
    return data


def _default_exif(data):
    """仅解析 APP1 的 TIFF 主目录。方向必须缺省或明确为单个 SHORT 1。"""
    if not data.startswith(b"Exif\0\0"):
        return False
    tiff = data[6:]
    order = {b"II*\0": "<", b"MM\0*": ">"}.get(tiff[:4])
    if order is None:
        return False
    start = struct.unpack_from(order + "I", tiff, 4)[0]
    count = struct.unpack_from(order + "H", tiff, start)[0]
    end = start + 2 + 12 * count
    if start < 8 or end + 4 > len(tiff):
        return False
    for offset in range(start + 2, end, 12):
        tag, kind, length, value = struct.unpack_from(order + "HHIH", tiff, offset)
        if tag == 0x0112 and (kind, length, value) != (3, 1, 1):
            return False
    return True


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
        if marker == b"\xe1":
            data = _read(stream, size)
            if data.startswith(b"Exif") and not _default_exif(data):
                return False
        else:
            stream.seek(size, 1)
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
        stream.seek(size + 4, 1)


def _webp(stream):
    end = int.from_bytes(_read(stream, 12)[4:8], "little") + 8
    if stream.seek(0, 2) < end:
        return "invalid_animation"
    stream.seek(12)
    seen = False
    while stream.tell() < end:
        kind, size = struct.unpack("<4sI", _read(stream, 8))
        next_chunk = stream.tell() + size + (size & 1)
        if kind in (b"ANIM", b"ANMF"):
            return "animated"
        if kind == b"VP8X":
            if size != 10:
                return "invalid_animation"
            if _read(stream, 1)[0] & 2:
                return "animated"
        if kind in (b"VP8 ", b"VP8L"):
            if seen:
                return "animated"
            seen = True
        stream.seek(next_chunk)
    return None if seen and stream.tell() == end else "invalid_animation"


def _tiff(stream):
    """经典 TIFF 的首个图像目录末尾非零偏移指向下一页。"""
    header = _read(stream, 8)
    order = "little" if header[:2] == b"II" else "big"
    start = int.from_bytes(header[4:], order)
    if start < 8:
        return "invalid_animation"
    stream.seek(start)
    count = int.from_bytes(_read(stream, 2), order)
    stream.seek(12 * count, 1)
    if int.from_bytes(_read(stream, 4), order):
        return "animated"
    return None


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

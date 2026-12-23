"""对照冷缓存和真实解码结果验证 CLI 与 Hook 的选图。"""

import base64
import json
import os
import random
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from test_contracts import (
    CLI,
    CODEX,
    HAS_WEBP,
    MCP,
    READ,
    IsolatedCase,
    b64,
    imgskim_common,
    imgskim_core,
    imgskim_hook,
    invoke_script,
    make_png,
)


@unittest.skipUnless(HAS_WEBP, "需要 cwebp")
class ImageCacheTests(IsolatedCase):
    def cli(self, *args, **env):
        return json.loads(invoke_script(CLI, self.local_png, *args, "--json", **env).stdout)

    def codex(self):
        payload = {"cwd": str(self.cwd), "tool_input": {"path": self.local_png.name}}
        output = invoke_script(CODEX, payload=payload).stdout
        return Path(json.loads(output)["hookSpecificOutput"]["updatedInput"]["path"]) if output else None

    def test_equal_size_and_mtime_still_select_current_pixels(self):
        original = Path(self.cli()["path"])
        old = original.read_bytes()
        self.assertEqual(self.codex(), original)
        stamp = self.local_png.stat().st_mtime_ns
        for replace, color in ((True, b"\xff\0\0"), (False, b"\0\xff\0")):
            raw = make_png(rows=[color * 1600] * 180)
            self.assertEqual(len(raw), len(self.png_bytes))
            source = self.cwd / "next.png" if replace else self.local_png
            source.write_bytes(raw)
            os.utime(source, ns=(stamp, stamp))
            if replace:
                source.replace(self.local_png)
            cold = Path(self.cli(IMGSKIM_CACHE_DIR=str(self.root / color.hex()))["path"]).read_bytes()
            self.assertNotEqual(cold, old)
            self.assertEqual(self.codex().read_bytes(), cold)
            warm = Path(self.cli()["path"])
            self.assertEqual(warm.read_bytes(), cold)
            self.assertEqual(self.cli(self.local_png)["results"][0]["path"], str(warm))
            self.assertEqual(self.local_png.read_bytes(), raw)
            old = cold

    def test_changed_during_encoding_is_not_published_or_counted(self):
        os.environ["IMGSKIM_STATS"] = "1"
        run = subprocess.run
        stamp = self.local_png.stat().st_mtime_ns

        def change_after_encode(*args, **kwargs):
            result = run(*args, **kwargs)
            self.local_png.write_bytes(make_png(rows=[b"\xff\0\0" * 1600] * 180))
            os.utime(self.local_png, ns=(stamp, stamp))
            return result

        with patch("subprocess.run", side_effect=change_after_encode):
            result = imgskim_core.slim_image(str(self.local_png))
        self.assertFalse(result["changed"])
        self.assertFalse(list(self.cache_dir.rglob("skim-*")))
        self.assertEqual(imgskim_common.read_stats()["changed_runs"], 0)

    def test_source_change_during_publication_only_revokes_our_new_copy(self):
        out = self.cwd / "out"
        out.mkdir()
        existing = out / "screen.webp"
        existing.write_bytes(b"untouched")
        publish = imgskim_core._publish_to_output_dir
        replace = os.replace

        def swap_source():
            self.local_png.write_bytes(make_png(rows=[b"\xff\0\0" * 1600] * 180))

        def change_during_publish(*args):
            swap_source()
            return publish(*args)

        def change_during_replace(src, dst):
            swap_source()
            replace(src, dst)

        with patch.object(imgskim_core, "_publish_to_output_dir", side_effect=change_during_publish):
            result = imgskim_core.slim_image(str(self.local_png), output_dir=out)
        self.assertEqual(result["reason"], "source_changed")
        self.assertEqual(list(out.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"untouched")
        self.local_png.write_bytes(self.png_bytes)
        with patch("os.replace", side_effect=change_during_replace):
            result = imgskim_core.slim_image(str(self.local_png))
        self.assertEqual(result["reason"], "source_changed")
        self.assertFalse(list(self.cache_dir.rglob("skim-*")))

    def test_writable_cache_is_rebuilt_without_chmod_on_its_alias(self):
        cache = Path(self.cli()["path"])
        cache.chmod(0o666)
        alias = self.cwd / "alias.webp"
        os.link(cache, alias)
        result = self.cli()
        self.assertTrue(result["changed"])
        self.assertEqual(Path(result["path"]).stat().st_mode & 0o777, 0o600)
        self.assertEqual(alias.stat().st_mode & 0o777, 0o666)

    def test_changed_source_does_not_retract_another_writers_output(self):
        out = self.cwd / "out"
        replacement = self.cwd / "replacement"
        replacement.write_bytes(b"other writer")
        publish = imgskim_core._publish_to_output_dir

        def replace_after_publish(*args):
            result = publish(*args)
            replacement.replace(out / "screen.webp")
            self.local_png.write_bytes(b"changed")
            return result

        with (
            patch.object(imgskim_core, "_publish_to_output_dir", side_effect=replace_after_publish),
            patch("os.link", side_effect=OSError),
        ):
            result = imgskim_core.slim_image(str(self.local_png), output_dir=out)
        self.assertEqual(result["reason"], "source_changed")
        self.assertEqual((out / "screen.webp").read_bytes(), b"other writer")

    @unittest.skipUnless(imgskim_core.find_sips() and imgskim_core.find_ffmpeg(), "需要 sips 和 FFmpeg")
    def test_jpeg_truncated_scan_with_eoi_is_rebuilt(self):
        with patch.object(imgskim_core, "find_cwebp", return_value=None):
            result = imgskim_core.slim_image(str(self.local_png))
            self.assertEqual(result.get("encoder"), "sips")
            cache = Path(result["path"])
            good = cache.read_bytes()
            damaged = good[: len(good) // 2] + b"\xff\xd9"
            cache.write_bytes(damaged)
            repair = imgskim_core.slim_image(str(self.local_png))
            self.assertTrue(repair["changed"])
            self.assertGreater(Path(repair["path"]).stat().st_size, len(damaged))

    def test_repair_requires_correct_format_size_and_actual_decoding(self):
        cache = Path(self.cli()["path"])
        good = cache.read_bytes()
        smaller = Path(self.cli("--max-edge", "640")["path"]).read_bytes()
        for damaged in (good[:32], good[:30] + bytes(len(good) - 30), make_png(1280, 144, 9), smaller):
            with self.subTest(size=len(damaged)):
                cache.write_bytes(damaged)
                self.assertEqual(self.codex().read_bytes(), good)
                os.utime(cache, (123, 123))
                self.assertEqual(self.cli()["path"], str(cache))
                self.assertEqual(cache.stat().st_mtime, 123)
        cache.write_bytes(good[:32])
        os.environ["IMGSKIM_STATS"] = "1"
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "cwebp")):
            self.assertFalse(imgskim_core.slim_image(str(self.local_png))["changed"])
        self.assertEqual(imgskim_common.read_stats()["saved_bytes"], 0)
        self.assertEqual(cache.read_bytes(), good[:32])

    def test_external_hook_does_not_relay_an_invalid_cached_copy(self):
        cli = self.cli()
        path = Path(cli["path"])
        raw = path.read_bytes()
        external = self.root / "legacy"
        external.write_text(f"#!{sys.executable}\nprint({json.dumps(cli)!r})\n")
        external.chmod(0o700)
        os.environ.update(IMGSKIM_BIN=str(external), IMGSKIM_STATS="1")
        path.write_bytes(raw[:32])
        self.assertIsNone(self.codex())
        path.write_bytes(make_png(1280, 144, 9))
        self.assertIsNone(self.codex())
        path.write_bytes(raw)
        computer = {
            "tool_name": "computer",
            "tool_response": [{"type": "image", "mimeType": "image/png", "data": b64(self.png_bytes)}],
        }
        self.assertFalse(invoke_script(MCP, payload=computer).stdout)
        self.assertEqual(imgskim_common.read_stats()["changed_runs"], 0)

    def test_inline_repair_from_response_only(self):
        raw = b64(self.png_bytes)
        read = {
            "tool_input": {"file_path": str(self.local_png)},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": raw}},
        }
        mcp = {"tool_response": [{"type": "image", "mimeType": "image/png", "data": raw}]}
        self.local_png.write_bytes(b"unrelated")
        for hook, payload in ((READ, read), (MCP, mcp)):
            original = invoke_script(hook, payload=payload).stdout
            self.assertTrue(original)
            (cache,) = imgskim_common.cache_dir_path().glob("skim-*")
            good = cache.read_bytes()
            cache.write_bytes(good[:32])
            self.assertEqual(invoke_script(hook, payload=payload).stdout, original)
            self.assertEqual(cache.read_bytes(), good)
        self.assertEqual(self.local_png.read_bytes(), b"unrelated")


# 32×16 合成 JPEG，左上、右上、左下、右下依次为红、绿、蓝、黄。
CORNERS = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYFBgYGBwkIBgcJBwYGCAsI"
    "CQoKCgoKBggLDAsKDAkKCgr/2wBDAQICAgICAgUDAwUKBwYHCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoK"
    "CgoKCgoKCgoKCgoKCgr/wAARCAAQACADAREAAhEBAxEB/8QAFwABAQEBAAAAAAAAAAAAAAAAAAgDCv/EABQQAQAAAAAAAAAA"
    "AAAAAAAAAAD/xAAYAQEAAwEAAAAAAAAAAAAAAAAAAwgKCf/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AIvV"
    "Td/AGaRkrASO1SLCAOxRgDWoAf/Z"
)


def exif_directory(orientation):
    order = ">" if orientation % 2 else "<"
    tiff = (b"MM" if order == ">" else b"II") + struct.pack(order + "HIHHHIH2xI", 42, 8, 1, 274, 3, 1, orientation, 0)
    return tiff if orientation else tiff[:13]


def oriented_jpeg(orientation):
    # 注释段使小尺寸样本也能经过 Read 和 computer 的压缩判断。
    padding = (b"\xff\xfe\xea\x62" + bytes(60000)) * 4
    segment = b""
    if orientation is not None:
        data = b"Exif\0\0" + exif_directory(orientation)
        segment = b"\xff\xe1" + struct.pack(">H", len(data) + 2) + data
    return CORNERS[:2] + segment + padding + CORNERS[2:]


def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def two_page_tiff():
    """两页 128×64 灰度图，按黑、白顺序排列。"""
    data = bytearray(b"II*\0\x08\0\0\0")
    for color in (0, 255):
        offset = len(data) + 2 + 9 * 12 + 4
        fields = [(256, 128), (257, 64), (258, 8), (259, 1), (262, 1), (273, offset), (277, 1), (278, 64), (279, 8192)]
        data += struct.pack("<H", len(fields))
        for tag, value in fields:
            data += struct.pack("<HHII", tag, 4 if tag in (273, 279) else 3, 1, value)
        data += struct.pack("<I", offset + 8192 if color == 0 else 0)
        data += bytes([color]) * 8192
    return bytes(data)


# 3×2 红、蓝两帧，各 200 毫秒。
ANIMATIONS = {
    "gif": base64.b64decode(
        "R0lGODlhAwACAIEAAP8AAAAAAAAAAAAAACH5BAAUAAAALAAAAAADAAIAAAgGAAEIHBgQACH5BAEUAAEALAAAAAADAAIAgQAA"
        "/wAAAAAAAAAAAAgGAAEIHBgQADs="
    ),
    "png": base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAMAAAACCAIAAAASFvFNAAAACGFjVEwAAAACAAAAAPONk3AAAAAaZmNUTAAAAAAAAAADAAAA"
        "AgAAAAAAAAAAAAEABQAANOobZQAAABBJREFUeJxj/M8ABUwwBgMAEykBA/DYB4QAAAAaZmNUTAAAAAEAAAADAAAAAgAAAAAA"
        "AAAAAAEABQAAr5nxsQAAABhmZEFUAAAAAnicY2Rg+M8ABkwQioGBAQARKwEDo1SK+AAAAABJRU5ErkJggg=="
    ),
    "webp": base64.b64decode(
        "UklGRoQAAABXRUJQVlA4WAoAAAACAAAAAgAAAQAAQU5JTQYAAAAAAAAAAABBTk1GKAAAAAAAAAAAAAIAAAEAAMgAAAJWUDhM"
        "DwAAAC8CQAAABxD9j/4HIqL/AQBBTk1GKAAAAAAAAAAAAAIAAAEAAMgAAABWUDhMDwAAAC8CQAAABxDR//4HIqL/AQA="
    ),
}

# 32×16，与 CORNERS 同尺寸。每帧 200 毫秒，依次为红、绿、蓝、黄、青、品红。
SIX_FRAME_GIF = base64.b64decode(
    "R0lGODlhIAAQAIEAAP8AAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQAFAAAACwAAAAAIAAQAAAIJwABCBxIsKDBgwgTKlzIsKHD"
    "hxAjSpxIsaLFixgzatzIsaPHjxADAgAh+QQBFAABACwAAAAAIAAQAIEA/wAAAAAAAAAAAAAIJwABCBxIsKDBgwgTKlzIsKHDhxAjSpxIsaLF"
    "ixgzatzIsaPHjxADAgAh+QQBFAABACwAAAAAIAAQAIEAAP8AAAAAAAAAAAAIJwABCBxIsKDBgwgTKlzIsKHDhxAjSpxIsaLFixgzatzIsaPH"
    "jxADAgAh+QQBFAABACwAAAAAIAAQAIH//wAAAAAAAAAAAAAIJwABCBxIsKDBgwgTKlzIsKHDhxAjSpxIsaLFixgzatzIsaPHjxADAgAh+QQB"
    "FAABACwAAAAAIAAQAIEA//8AAAAAAAAAAAAIJwABCBxIsKDBgwgTKlzIsKHDhxAjSpxIsaLFixgzatzIsaPHjxADAgAh+QQBFAABACwAAAAA"
    "IAAQAIH/AP8AAAAAAAAAAAAIJwABCBxIsKDBgwgTKlzIsKHDhxAjSpxIsaLFixgzatzIsaPHjxADAgA7"
)


class PreservationTests(IsolatedCase):
    def test_protected_images_never_reach_external_encoder(self):
        # 这份固定样本的每帧都有一个图形控制扩展。
        self.assertEqual(SIX_FRAME_GIF.count(b"\x21\xf9\x04"), 6)
        # 模拟只输出静态图且忽略 EXIF 的旧版程序。副本的尺寸与节省比例均合格。
        copy = self.root / "still.png"
        copy.write_bytes(make_png(32, 16, compression=9))
        self.assertLess(copy.stat().st_size, len(SIX_FRAME_GIF) * 0.95)
        marker = self.root / "called"
        external = self.root / "external"
        result = {"changed": True, "path": str(copy), "mime": "image/png"}
        external.write_text(
            f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\nprint({json.dumps(result)!r})\n"
        )
        external.chmod(0o700)
        os.environ.update(IMGSKIM_BIN=str(external), IMGSKIM_STATS="1")
        self.assert_preserved_by_hooks(SIX_FRAME_GIF, "gif", "image/gif")
        self.assert_preserved_by_hooks(oriented_jpeg(6), "jpg", "image/jpeg")
        for orientation in (0, *range(2, 9)):
            with self.subTest(orientation=orientation):
                self.assertIsNone(imgskim_hook.shrink_bytes(oriented_jpeg(orientation), "image/jpeg", no_resize=True))
        for ext, raw in ANIMATIONS.items():
            for data in (raw, raw[:38]):
                with self.subTest(ext=ext, size=len(data)):
                    self.assertIsNone(imgskim_hook.shrink_bytes(data, "image/" + ext, no_resize=True))
        self.assertFalse(marker.exists())
        self.assertEqual(imgskim_common.read_stats()["saved_bytes"], 0)
        # 反向验证外部程序确实可执行，普通静态图能到达它。
        imgskim_hook.shrink_bytes(oriented_jpeg(1), "image/jpeg")
        self.assertTrue(marker.exists())

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp 生成旧副本")
    def test_cached_copy_without_orientation_cannot_replace_rotated_jpeg(self):
        path = self.cwd / "portrait.jpg"
        raw = oriented_jpeg(6)
        path.write_bytes(raw)
        # 只在预置旧缓存时跳过方向判断，沿用真实缓存键和编码参数。
        with patch.object(imgskim_core, "preservation_reason", return_value=None):
            legacy = imgskim_core.slim_image(str(path), no_resize=True)
        self.assertTrue(legacy["changed"])
        self.assertEqual(legacy["new_dims"], (32, 16))
        result = json.loads(invoke_script(CLI, path, "--no-resize", "--json").stdout)
        self.assertEqual((result["path"], result["reason"]), (str(path), "exif_orientation"))
        self.assertEqual(path.read_bytes(), raw)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_mcp_mixed_response_keeps_protected_blocks_during_fallback(self):
        gif = {"type": "image", "data": b64(SIX_FRAME_GIF), "mimeType": "image/gif", "_meta": {"index": 0}}
        source = {"type": "base64", "media_type": "image/jpeg", "data": b64(oriented_jpeg(6))}
        jpeg = {"type": "image", "source": source, "annotations": {"priority": 0.5}}
        static = {"type": "image", "data": b64(self.png_bytes), "mimeType": "image/png"}
        payload = {"tool_name": "mcp__computer__screenshot", "tool_response": [gif, static, jpeg]}
        blocked = self.root / "blocked"
        blocked.write_bytes(b"occupied")
        os.environ.update(IMGSKIM_MCP_MIN_B64="0", IMGSKIM_STATS="1", IMGSKIM_STATS_DIR=str(self.root / "stats"))
        for env in ({"IMGSKIM_BIN": str(CLI)}, {"IMGSKIM_CACHE_DIR": str(blocked)}):
            with self.subTest(env=env):
                imgskim_common.reset_stats()
                proc = invoke_script(MCP, payload=payload, **env)
                self.assertTrue(proc.stdout, "混合响应中的静态 PNG 应能独立转码")
                first, middle, last = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]
                self.assertEqual((first, last), (gif, jpeg))
                self.assertEqual(middle["mimeType"], "image/webp")
                data = base64.b64decode(middle["data"])
                copy = self.cwd / "computer.webp"
                copy.write_bytes(data)
                self.assertEqual(imgskim_core.read_dims_fast(copy), (1600, 180))
                stats = imgskim_common.read_stats()
                self.assertEqual((stats["changed_runs"], stats["saved_bytes"]), (1, len(self.png_bytes) - len(data)))
                self.assertFalse(list(self.root.glob("imgskim-*")))
        self.assertEqual(blocked.read_bytes(), b"occupied")

    def test_external_offload_preserves_frames_or_returns_only_a_notice(self):
        meta = {"annotations": {"priority": 0.5}, "_meta": {"index": 1}}
        source = {"type": "base64", "media_type": "image/gif", "data": b64(SIX_FRAME_GIF)}
        payload = {"tool_response": [{"type": "image", "source": source, **meta}]}
        os.environ.update(IMGSKIM_MCP_MODE="offload", IMGSKIM_MCP_MIN_B64="0", IMGSKIM_BIN=str(CLI))
        proc = invoke_script(MCP, payload=payload)
        notice = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]
        saved = Path(notice["text"].split("至 ")[1][:-1])
        self.assertEqual(saved.read_bytes(), SIX_FRAME_GIF)
        self.assertEqual(notice, {"type": "text", "text": notice["text"], **meta})
        failed = invoke_script(MCP, payload=payload, IMGSKIM_CACHE_DIR=str(self.local_png))
        error = json.loads(failed.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]
        self.assertEqual(error, {"type": "text", "text": error["text"], **meta})
        self.assertIn("失败", error["text"])
        self.assertNotIn(source["data"], failed.stdout)
        self.assertNotIn(str(self.root), failed.stdout)
        self.assertEqual(self.local_png.read_bytes(), self.png_bytes)

    def test_external_timeout_does_not_count_savings(self):
        os.environ.update(IMGSKIM_BIN="external", IMGSKIM_STATS="1")
        with patch("subprocess.check_output", side_effect=subprocess.TimeoutExpired("external", 1)) as encoder:
            self.assertIsNone(imgskim_hook.shrink_bytes(self.png_bytes, "image/png"))
        encoder.assert_called_once()
        self.assertFalse(Path(encoder.call_args.args[0][1]).exists())
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"], stats["saved_bytes"]), (1, 0, 0))

    @unittest.skipUnless(HAS_WEBP or imgskim_core.find_sips() or imgskim_core.find_ffmpeg(), "需要解码器验证外部 PNG")
    def test_external_read_uses_authorized_bytes_and_exact_savings(self):
        def sized_png(size):
            # 使用合法文本块精确调整大小，避免解码器将 IEND 后的填充误判为另一张图。
            png = make_png(64, 32, compression=9)
            note = b"key\0" + b"x" * (size - len(png) - 16)
            return png[:-12] + png_chunk(b"tEXt", note) + png[-12:]

        raw = sized_png(1000)
        alias = self.cwd / "alias.png"
        os.link(self.local_png, alias)
        payload = {
            "tool_input": {"file_path": str(alias)},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": b64(raw)}},
        }
        copy = self.root / "copy.png"
        result = {"changed": True, "path": str(copy), "mime": "image/png", "orig_dims": [64, 32], "new_dims": [64, 32]}
        external = self.root / "external"
        external.write_text(
            f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
            f"assert Path(sys.argv[1]).read_bytes() == {raw!r}\nprint({json.dumps(result)!r})\n"
        )
        external.chmod(0o700)
        os.environ.update(IMGSKIM_STATS="1", IMGSKIM_BIN=str(external))
        copy.write_bytes(sized_png(950))
        proc = invoke_script(READ, payload=payload)
        self.assertTrue(proc.stdout, "1,000 字节的授权响应应接受 950 字节的副本")
        output = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]
        self.assertEqual(base64.b64decode(output["file"]["base64"]), copy.read_bytes())
        copy.write_bytes(sized_png(951))
        self.assertFalse(invoke_script(READ, payload=payload).stdout)
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["changed_runs"], stats["saved_bytes"]), (1, 50))
        self.assertTrue(alias.samefile(self.local_png))
        self.assertEqual(alias.read_bytes(), self.png_bytes)
        self.assertFalse(list(self.root.glob("imgskim-*")))

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp 合成透明 WebP 并解码 JPEG")
    def test_external_jpeg_requires_confirmed_opacity_without_sips(self):
        # 与 JPEG 候选同尺寸，首像素透明，保留足够的像素差异以满足体积门槛。
        rng = random.Random(17)
        rows = [rng.randbytes(32 * 3) for _ in range(16)]
        png = make_png(32, 16, rows=rows)
        alpha = png_chunk(b"tRNS", struct.pack(">HHH", *rows[0][:3]))
        self.local_png.write_bytes(png[:33] + alpha + png[33:])
        webp = self.cwd / "alpha.webp"
        subprocess.run([imgskim_core.find_cwebp(), "-quiet", "-lossless", self.local_png, "-o", webp], check=True)
        self.assertGreater(webp.stat().st_size * 0.95, len(CORNERS))
        self.assertLess(webp.stat().st_size, 100000)

        candidate = self.cwd / "copy.jpg"
        candidate.write_bytes(CORNERS)
        result = {"changed": True, "path": str(candidate), "mime": "image/jpeg"}
        external = self.root / "external"
        external.write_text(f"#!{sys.executable}\nprint({json.dumps(result)!r})\n")
        external.chmod(0o700)
        os.environ.update(IMGSKIM_BIN=str(external), IMGSKIM_STATS="1")
        with (
            patch.object(imgskim_hook, "find_sips", return_value=None),
            patch.object(imgskim_core, "find_sips", return_value=None),
        ):
            self.assertIsNone(imgskim_hook.shrink_bytes(webp.read_bytes(), "image/webp", no_resize=True))
            self.assertIsNone(imgskim_hook.shrink_bytes(png, "image/png"))
            self.assertEqual(imgskim_common.read_stats()["saved_bytes"], 0)
            # 同一副本可以正常解码，JPEG 原图不需要再探测透明度。
            data, _ = imgskim_hook.shrink_bytes(oriented_jpeg(None), "image/jpeg")
            self.assertEqual(data, CORNERS)

    def test_orientation_in_png_webp_and_tiff(self):
        # 单帧无损 WebP，EXIF 块紧跟图像数据。覆盖原始 TIFF 和带 Exif 前缀的两种写法。
        frame = base64.b64decode("UklGRhwAAABXRUJQVlA4TA8AAAAvAAAAAAcQ/Y/+ByKi/wEA")[12:]
        header = b"VP8X" + struct.pack("<I", 10) + b"\x08" + bytes(9)
        for value in range(10):
            tiff = exif_directory(value)
            exif = (b"Exif\0\0" if value % 2 else b"") + tiff
            body = b"WEBP" + header + frame + b"EXIF" + struct.pack("<I", len(exif)) + exif + bytes(len(exif) % 2)
            png = self.png_bytes[:33] + png_chunk(b"eXIf", tiff) + self.png_bytes[33:]
            webp = b"RIFF" + struct.pack("<I", len(body)) + body
            for fmt, raw in (("tiff", tiff), ("webp", webp), ("png", png)):
                with self.subTest(fmt=fmt, orientation=value):
                    path = self.cwd / ("sample." + fmt)
                    path.write_bytes(raw)
                    result = imgskim_core.preservation_reason(path, fmt)
                    if value == 1:
                        self.assertIsNone(result)
                    elif not value:
                        self.assertIsNotNone(result)
                    else:
                        self.assertEqual(result, "exif_orientation")
            if value == 6:
                self.assert_preserved_by_hooks(png, "png", "image/png")
        # VP8X 声明了 EXIF，但对应块缺失时也不能确认方向。
        body = b"WEBP" + header + frame
        path = self.cwd / "missing.webp"
        path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
        self.assertEqual(imgskim_core.slim_image(str(path))["reason"], "exif_orientation")

    @unittest.skipUnless(imgskim_core.find_sips(), "需要 macOS sips")
    def test_sips_only_converts_confirmed_opaque_images_to_jpeg(self):
        raw = self.png_bytes
        # 真彩 PNG 用 tRNS 指定透明色，不含独立 alpha 通道。
        transparent = raw[:33] + png_chunk(b"tRNS", struct.pack(">HHH", 16, 128, 240)) + raw[33:]
        self.local_png.write_bytes(transparent)
        with patch.object(imgskim_core, "find_cwebp", return_value=None):
            for preview in (True, False):
                info = imgskim_core.slim_image(str(self.local_png), dry_run=preview)
                self.assertEqual(info.get("reason"), "transparency")
                self.assertEqual(info["path"], str(self.local_png))
            self.assertFalse(self.cache_dir.exists())
            self.local_png.write_bytes(raw)
            opaque = imgskim_core.slim_image(str(self.local_png))
            self.assertEqual(opaque["mime"], "image/jpeg")
            with patch("subprocess.check_output", side_effect=OSError):
                self.assertEqual(imgskim_core.slim_image(str(self.local_png))["reason"], "transparency")

        # 外部 CLI 即使提供了能解码、满足尺寸和体积要求的 JPEG，也不能覆盖透明图。
        external = self.root / "legacy"
        external.write_text(f"#!{sys.executable}\nprint({json.dumps(opaque)!r})\n")
        external.chmod(0o700)
        os.environ["IMGSKIM_BIN"] = str(external)
        self.assertIsNotNone(imgskim_hook.run_imgskim(str(self.local_png)))
        self.local_png.write_bytes(transparent)
        self.assertIsNone(imgskim_hook.run_imgskim(str(self.local_png)))

    def test_detected_format_controls_skips_and_encoder_selection(self):
        path = self.cwd / "photo.jpg"
        path.write_bytes(make_png(320, 160))
        if HAS_WEBP:
            self.assertTrue(imgskim_core.slim_image(str(path))["changed"])
        self.local_png.write_bytes(CORNERS)
        info = imgskim_core.slim_image(str(self.local_png))
        self.assertEqual((info["reason"], info["mime"]), ("already_small", "image/jpeg"))
        self.local_png.write_bytes(base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="))
        with (
            patch.object(imgskim_core, "find_sips", return_value=None),
            patch.object(imgskim_core, "find_cwebp", return_value="cwebp"),
            patch.object(imgskim_core, "find_ffmpeg", return_value="ffmpeg"),
        ):
            self.assertEqual(imgskim_core.slim_image(str(self.local_png), dry_run=True)["encoder"], "ffmpeg")

    def assert_preserved_by_hooks(self, raw, suffix, mime):
        path = self.cwd / ("sample." + suffix)
        path.write_bytes(raw)
        codex = {"cwd": str(self.cwd), "tool_input": {"path": path.name}}
        read = {
            "tool_input": {"file_path": str(path)},
            "tool_response": {"type": "image", "file": {"type": mime, "base64": b64(raw)}},
        }
        mcp = {"tool_name": "mcp__computer", "tool_response": [{"type": "image", "mimeType": mime, "data": b64(raw)}]}
        for hook, payload in ((CODEX, codex), (READ, read), (MCP, mcp)):
            self.assertFalse(invoke_script(hook, payload=payload, IMGSKIM_MCP_MIN_B64="0").stdout)
        response = invoke_script(MCP, payload=mcp, IMGSKIM_MCP_MIN_B64="0", IMGSKIM_MCP_MODE="offload")
        text = json.loads(response.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]["text"]
        self.assertEqual(Path(text.split("至 ")[1][:-1]).read_bytes(), raw)
        self.assertEqual(path.read_bytes(), raw)

    def test_exif_orientation_precedes_cache_and_non_resizing_encoders(self):
        os.environ["IMGSKIM_STATS"] = "1"
        path = self.cwd / "portrait.jpg"
        for orientation in (None, *range(1, 9), 0, 9):
            with self.subTest(orientation=orientation):
                raw = oriented_jpeg(orientation)
                path.write_bytes(raw)
                info = json.loads(invoke_script(CLI, path, "--no-resize", "--json").stdout)
                if orientation in (1, None):
                    if HAS_WEBP:
                        self.assertTrue(info["changed"], info)
                        self.assertEqual(info["new_dims"], [32, 16])
                    continue
                self.assertEqual(info["path"], str(path))
                self.assertEqual(info["reason"], "exif_orientation")
                self.assertEqual(path.read_bytes(), raw)
        imgskim_common.reset_stats()
        self.assert_preserved_by_hooks(oriented_jpeg(6), "jpg", "image/jpeg")
        self.assertEqual(imgskim_common.read_stats()["saved_bytes"], 0)

    def test_frames_and_incomplete_controls_survive_mixed_batch_and_hooks(self):
        os.environ["IMGSKIM_STATS"] = "1"
        for suffix, raw in {**ANIMATIONS, "tiff": two_page_tiff()}.items():
            with self.subTest(suffix=suffix):
                path = self.cwd / ("animated." + suffix)
                path.write_bytes(raw)
                truncated = self.cwd / ("partial." + suffix)
                truncated.write_bytes(raw[:38])
                imgskim_common.reset_stats()
                batch = json.loads(invoke_script(CLI, path, truncated, self.local_png, "--json").stdout)
                whole, partial, static = batch["results"]
                self.assertEqual((whole["reason"], whole["path"]), ("animated", str(path)))
                self.assertIn(partial["reason"], ("animated", "invalid_animation"))
                self.assertEqual(partial["path"], str(truncated))
                if HAS_WEBP:
                    self.assertTrue(static["changed"])
                self.assert_preserved_by_hooks(raw, suffix, "image/" + suffix)
                self.assertEqual(imgskim_common.read_stats()["changed_runs"], int(static["changed"]))
                self.assertEqual(path.read_bytes(), raw)

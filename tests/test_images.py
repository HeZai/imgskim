"""对照冷缓存和真实解码结果验证 CLI 与 Hook 的选图。"""

import base64
import json
import os
import struct
import subprocess
import sys
import unittest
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


def oriented_jpeg(orientation):
    # 注释段使小尺寸样本也能经过 Read 和 computer 的压缩判断。
    padding = (b"\xff\xfe\xea\x62" + bytes(60000)) * 4
    segment = b""
    if orientation is not None:
        order = ">" if orientation % 2 else "<"
        tiff = (b"MM" if order == ">" else b"II") + struct.pack(
            order + "HIHHHIH2xI", 42, 8, 1, 274, 3, 1, orientation, 0
        )
        if not orientation:
            tiff = tiff[:13]
        data = b"Exif\0\0" + tiff
        segment = b"\xff\xe1" + struct.pack(">H", len(data) + 2) + data
    return CORNERS[:2] + segment + padding + CORNERS[2:]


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


class PreservationTests(IsolatedCase):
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

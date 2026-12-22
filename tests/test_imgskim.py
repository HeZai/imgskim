"""使用隔离目录、合成图片和各端真实的 JSON 输入结构验证 CLI 与 Hook。"""

import base64
import json
import os
import runpy
import shutil
import stat
import struct
import subprocess
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin" / "imgskim"
MCP = ROOT / "hooks/claude/shrink_mcp_image.py"
READ = ROOT / "hooks/claude/shrink_read_image.py"
CODEX = ROOT / "hooks/codex/shrink_view_image.py"
GUARD = ROOT / "hooks/shared/guard_fullpage.py"
API = runpy.run_path(str(CLI))
HAS_WEBP = bool(API["find_cwebp"]())


def png(width=1600, height=180):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    pixels = (b"\0" + b"\x10\x80\xf0" * width) * height
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels, 0)) + chunk(b"IEND", b"")
    )


def tiff():
    pixels = b"\x10\x80\xf0" * 1600 * 200
    entries = [
        (256, 4, 1, 1600),
        (257, 4, 1, 200),
        (258, 3, 3, 134),
        (259, 3, 1, 1),
        (262, 3, 1, 2),
        (273, 4, 1, 140),
        (277, 3, 1, 3),
        (278, 4, 1, 200),
        (279, 4, 1, len(pixels)),
        (284, 3, 1, 1),
    ]
    header = b"II" + struct.pack("<HIH", 42, 8, len(entries))
    return header + b"".join(struct.pack("<HHII", *e) for e in entries) + struct.pack("<IHHH", 0, 8, 8, 8) + pixels


def b64(data):
    return base64.b64encode(data).decode("ascii")


def invoke(script, *args, payload=None, **env):
    result = subprocess.run(
        [script, *args],
        input=json.dumps(payload),
        env={**os.environ, **env},
        text=True,
        capture_output=True,
        timeout=25,
        check=True,
    )
    return json.loads(result.stdout) if result.stdout else {}


class ImgskimTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="isk-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = patch.dict(
            os.environ,
            {
                "HOME": temp.name,
                "TMPDIR": temp.name,
                "PATH": os.environ["PATH"],
                "IMGSKIM_CACHE_DIR": str(self.root / "cache"),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.source = self.root / "frame.png"
        self.source.write_bytes(png())
        self.source.chmod(0o600)

    def age(self, file, hours):
        stamp = time.time() - hours * 3600
        os.utime(file, (stamp, stamp))

    def test_cleanup_opt_in_and_scope(self):
        cache = API["private_cache"]()
        original = cache / ("skim-" + "1" * 16 + ".webp")
        stale = cache / ("skim-" + "2" * 16 + ".jpg")
        offload = cache / ("mcp-" + "3" * 32 + ".png")
        unrelated = cache / "my.orig.png"
        recent = cache / ("skim-" + "4" * 16 + ".webp")
        link = cache / ("skim-" + "5" * 16 + ".webp")
        for file in (original, stale, offload, unrelated, recent):
            file.write_bytes(b"fixture")
            self.age(file, 25)
        self.age(recent, 3)
        link.symlink_to(unrelated)
        clean = API["cleanup_cache"]
        with patch.dict(os.environ, IMGSKIM_CACHE_TTL_HOURS="1"):
            clean(cache, original.stat())
        self.assertTrue(stale.exists())
        for ttl in ("0", "-1", "oops"):
            with patch.dict(os.environ, IMGSKIM_CACHE_CLEANUP="1", IMGSKIM_CACHE_TTL_HOURS=ttl):
                clean(cache, original.stat())
                self.assertTrue(stale.exists())
        with patch.dict(os.environ, IMGSKIM_CACHE_CLEANUP="1"):
            clean(cache, original.stat())
            self.assertFalse(stale.exists())
            self.assertFalse(offload.exists())
            self.assertTrue(recent.exists())
            os.environ["IMGSKIM_CACHE_TTL_HOURS"] = "2"
            clean(cache, original.stat())
            self.assertFalse(recent.exists())
        self.assertTrue(original.exists() and unrelated.exists() and link.is_symlink())

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_cache_hit_and_permissions(self):
        before = self.source.read_bytes()
        result = invoke(CLI, self.source, "--json")
        self.assertEqual(result["new_dims"], [1280, 144])
        output = Path(result["path"])
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(output.parent.stat().st_mode), 0o700)
        self.age(output, 25)
        old = output.stat().st_mtime_ns
        invoke(CLI, self.source, "--json")
        self.assertEqual(output.stat().st_mtime_ns, old)
        invoke(CLI, self.source, "--json", IMGSKIM_CACHE_CLEANUP="1")
        self.assertGreater(output.stat().st_mtime_ns, old)
        self.assertEqual(self.source.read_bytes(), before)

    def test_unsafe_cache_is_rejected(self):
        cache = self.root / "cache"
        cache.mkdir()
        target = cache / f"imgskim-{os.getuid()}"
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(PermissionError):
            API["private_cache"]()

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_symlink_tiers_and_codex(self):
        for name in ("frame.orig.png", "grid.png"):
            (self.root / name).symlink_to(self.source)
        self.assertEqual(invoke(CLI, self.root / "frame.orig.png", "--json")["reason"], "orig_bypass")
        self.assertEqual(invoke(CLI, self.root / "grid.png", "--json")["tier"], "detail")
        payload = {"cwd": str(self.root), "tool_input": {"path": "grid.png", "detail": "high"}}
        result = invoke(CODEX, payload=payload)["hookSpecificOutput"]
        self.assertEqual(result["permissionDecision"], "allow")
        self.assertEqual(result["updatedInput"]["detail"], "high")
        self.assertEqual(API["read_dims_fast"](result["updatedInput"]["path"]), (1600, 180))

    def test_tiff_mime(self):
        original = self.root / "file.orig.tiff"
        original.write_bytes(tiff())
        self.assertEqual(invoke(CLI, original, "--json")["mime"], "image/tiff")

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_tiff_without_sips(self):
        path = self.root / "input.tif"
        path.write_bytes(tiff())
        slim = API["slim_image"]
        # 用实际编码结果独立核对当前 cwebp 的 TIFF 支持。
        probe = subprocess.run(
            [API["find_cwebp"](), "-quiet", str(path), "-o", self.root / "probe.webp"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        with patch.dict(slim.__globals__, find_sips=lambda: None, find_ffmpeg=lambda: None):
            if probe.returncode and "TIFF support not compiled" in probe.stderr:
                self.assertEqual(slim(str(path))["reason"], "unsupported_format")
                return
            self.assertEqual(probe.returncode, 0, probe.stderr)
            for _ in range(2):
                result = slim(str(path))
                self.assertTrue(result["changed"], result)
                self.assertEqual(tuple(result["orig_dims"]), (1600, 200))
                self.assertEqual(tuple(result["new_dims"]), (1280, 160))
            self.assertEqual(tuple(slim(str(path), no_resize=True)["new_dims"]), (1600, 200))

    @unittest.skipUnless(HAS_WEBP and API["find_sips"](), "需要 cwebp 和 sips")
    def test_tiff_uses_sips_when_cwebp_lacks_tiff(self):
        path = self.root / "input.tif"
        path.write_bytes(tiff())
        slim = API["slim_image"]
        with patch.dict(slim.__globals__, _cwebp_has_tiff=lambda executable: False):
            result = slim(str(path))
        self.assertTrue(result["changed"], result)
        self.assertEqual(result["encoder"], "cwebp")
        self.assertEqual(tuple(result["new_dims"]), (1280, 160))
        self.assertEqual(path.read_bytes(), tiff())

    def test_read_and_warn_do_not_approve(self):
        payload = {"tool_input": {"file_path": str(self.source)}}
        self.assertEqual(invoke(READ, payload=payload), {})
        payload = {"tool_input": {"fullPage": True}}
        warn = invoke(GUARD, payload=payload, IMGSKIM_FULLPAGE_ACTION="warn")["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", warn)
        self.assertIn("additionalContext", warn)
        self.assertEqual(invoke(GUARD, payload=payload)["hookSpecificOutput"]["permissionDecision"], "deny")
        payload["tool_input"]["filePath"] = "shot.png"
        self.assertEqual(invoke(GUARD, payload=payload), {})

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_read_replaces_only_authorized_response(self):
        raw = png()
        file = {
            "type": "image/png",
            "base64": b64(raw),
            "originalSize": len(raw),
            "dimensions": {"originalWidth": 3200},
        }
        payload = {
            "tool_input": {"file_path": str(self.root / "absent.png")},
            "tool_response": {"type": "image", "file": file},
        }
        response = invoke(READ, payload=payload)["hookSpecificOutput"]
        self.assertEqual(response["hookEventName"], "PostToolUse")
        self.assertNotIn("permissionDecision", response)
        updated = response["updatedToolOutput"]["file"]
        self.assertEqual(updated["type"], "image/webp")
        self.assertEqual(updated["originalSize"], len(raw))
        self.assertEqual(updated["dimensions"]["originalWidth"], 3200)
        self.assertEqual(updated["dimensions"]["displayWidth"], 1280)
        payload["tool_input"]["file_path"] = "skip.orig.png"
        self.assertEqual(invoke(READ, payload=payload), {})

    def test_offload_small_and_failed_encoding(self):
        small, big = png(8, 8), png()
        blocks = [
            {"type": "image", "data": b64(small), "mimeType": "image/png"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64(big)}},
            {"type": "text", "text": "keep me"},
        ]
        payload = {"tool_response": {"content": blocks, "isError": False}}
        response = invoke(MCP, payload=payload, IMGSKIM_MCP_MODE="offload", IMGSKIM_BIN="/usr/bin/false")
        updated = response["hookSpecificOutput"]["updatedToolOutput"]
        self.assertFalse(updated["isError"])
        self.assertEqual(updated["content"][2], blocks[2])
        for block, raw in zip(updated["content"], (small, big)):
            self.assertEqual(block["type"], "text")
            file = Path(block["text"].split("至 ", 1)[1][:-1])
            self.assertEqual(file.read_bytes(), raw)
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_mcp_coordinates_and_offload(self):
        block = {"type": "image", "data": b64(png()), "mimeType": "image/png"}
        payload = {"tool_name": "mcp__computer__screenshot", "tool_response": [block]}
        output = invoke(MCP, payload=payload)["hookSpecificOutput"]["updatedToolOutput"][0]
        self.assertEqual(output["mimeType"], "image/webp")
        webp = self.root / "check.webp"
        webp.write_bytes(base64.b64decode(output["data"]))
        self.assertEqual(API["read_dims_fast"](webp), (1600, 180))
        payload["tool_response"] = [output]
        result = invoke(MCP, payload=payload, IMGSKIM_MCP_MODE="offload", IMGSKIM_MCP_MIN_B64="0")
        self.assertEqual(result["hookSpecificOutput"]["updatedToolOutput"][0]["type"], "text")

    def test_offload_write_failure_never_returns_base64(self):
        block = {"type": "image", "data": b64(png(8, 8)), "mimeType": "image/png"}
        result = invoke(
            MCP, payload={"tool_response": [block]}, IMGSKIM_MCP_MODE="offload", IMGSKIM_CACHE_DIR=str(self.source)
        )
        output = result["hookSpecificOutput"]["updatedToolOutput"][0]
        self.assertEqual(output["type"], "text")
        self.assertIn("落盘失败", output["text"])
        self.assertNotIn(block["data"], output["text"])

    def test_install_and_examples_with_spaces(self):
        repo = self.root / "tool kit"
        for directory in ("bin", "lib", "hooks", "scripts", "examples"):
            shutil.copytree(ROOT / directory, repo / directory)
        target = self.root / ".local/bin/imgskim"
        target.parent.mkdir(parents=True)
        target.write_text("existing")
        install = repo / "scripts/install.sh"
        self.assertNotEqual(subprocess.run([install], capture_output=True).returncode, 0)
        self.assertEqual(target.read_text(), "existing")
        target.unlink()
        target.symlink_to(self.source)
        self.assertNotEqual(subprocess.run([install], capture_output=True).returncode, 0)
        self.assertTrue(target.samefile(self.source))
        target.unlink()
        for _ in range(2):
            subprocess.run([install], check=True, capture_output=True)
        self.assertTrue(target.samefile(repo / "bin/imgskim"))
        self.assertEqual(invoke(target, self.root / "missing.png", "--json")["reason"], "missing")
        for example in (repo / "examples").glob("*hooks.json"):
            config = json.loads(example.read_text())
            events = config.get("hooks") or config["imgskim-guard"]
            for event, groups in events.items():
                for group in groups:
                    if group["matcher"] == "Read":
                        self.assertEqual(event, "PostToolUse")
                    for hook in group["hooks"]:
                        command = hook["command"].replace("/path/to/imgskim", str(repo))
                        subprocess.run(
                            ["/bin/sh", "-c", command], input="{}", text=True, capture_output=True, check=True
                        )

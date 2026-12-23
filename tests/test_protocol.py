"""异常 Hook 载荷与诊断脱敏回归。"""

import json
import os
import struct
import zlib
from pathlib import Path
from unittest import skipUnless

from test_contracts import CLI, CODEX, HAS_WEBP, MCP, READ, IsolatedCase, b64, imgskim_common, invoke_script, make_png


class ProtocolTests(IsolatedCase):
    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_mcp_threshold_is_inclusive_and_does_not_limit_offload(self):
        png = make_png(320, 100)
        data = b"key\0" + b"x" * (135000 - len(png) - 16)
        chunk = struct.pack(">I", len(data)) + b"tEXt" + data + struct.pack(">I", zlib.crc32(b"tEXt" + data))
        raw = png[:-12] + chunk + png[-12:]
        self.assertEqual(len(b64(raw)), 180000)
        payload = {"tool_response": [{"type": "image", "mimeType": "image/png", "data": b64(raw)}]}
        for limit in (179999, 180000, 180001):
            with self.subTest(limit=limit):
                proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MIN_B64=str(limit))
                self.assertEqual(bool(proc.stdout), limit <= 180000)
        proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload", IMGSKIM_MCP_MIN_B64="180001")
        target = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]["text"]
        self.assertEqual(Path(target.split("至 ")[1][:-1]).read_bytes(), raw)

    def test_malformed_images_never_escape_offload(self):
        raw = b64(self.png_bytes)
        cases = [
            {"type": "image", "data": raw, "mimeType": 42},
            {"type": "image", "source": {"type": "base64", "media_type": {"secret": raw}, "data": raw}},
            {"type": "image", "mimeType": "image/png"},
            {"type": "image", "data": "INVALID?", "mimeType": "image/png"},
            {"type": "image", "data": "", "mimeType": "image/png"},
        ]
        other = {"type": "text", "text": "keep"}
        os.environ.update(IMGSKIM_MCP_MIN_B64="0", IMGSKIM_STATS="1")
        for content in ([cases[0]], [other, *cases], {"content": [*cases, other], "isError": False}):
            payload = {"tool_response": content}
            self.assertFalse(invoke_script(MCP, payload=payload).stdout)
            for workers in ("1", "4"):
                proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload", IMGSKIM_MCP_CONCURRENCY=workers)
                self.assertTrue(proc.stdout)
                self.assertNotIn(raw, proc.stdout)
                self.assertNotIn("INVALID?", proc.stdout)
                result = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]
                if isinstance(content, dict):
                    self.assertFalse(result["isError"])
                    result = result["content"]
                    self.assertEqual(result[-1], other)
                elif len(content) > 1:
                    self.assertEqual(result[0], other)
                self.assertTrue(all(b["type"] == "text" for b in result))
        self.assertEqual(imgskim_common.read_stats()["changed_runs"], 0)

    def test_offload_preserves_cache_control_even_if_cache_root_cannot_expand(self):
        source = {"type": "base64", "media_type": "image/png", "data": b64(self.png_bytes)}
        control = {"type": "ephemeral"}
        block = {"type": "image", "source": source, "cache_control": control}
        for root in (str(self.cache_dir), "~imgskim_missing_user_1358/secret"):
            proc = invoke_script(
                MCP,
                payload={"tool_response": [block]},
                IMGSKIM_CACHE_DIR=root,
                IMGSKIM_MCP_MODE="offload",
                IMGSKIM_STATS="1",
            )
            notice = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]
            self.assertEqual(notice["type"], "text")
            self.assertEqual(notice.get("cache_control"), control)
            self.assertNotIn(source["data"], proc.stdout)
            self.assertNotIn("secret", proc.stdout + proc.stderr)
            if root.startswith("~"):
                self.assertIn("失败", notice["text"])

    def test_debug_never_echoes_arbitrary_paths_uris_or_mime(self):
        sentinel = "NEVERPRINT_THIS_SECRET"
        os.environ["IMGSKIM_STATS"] = "1"
        for name in (f"relative/{sentinel}/", f"/{sentinel}/", f"{sentinel}.png", f"https://host/?q={sentinel}"):
            plain = invoke_script(CLI, name, "--json")
            debug = invoke_script(CLI, name, "--json", "--debug")
            self.assertEqual(debug.stdout, plain.stdout)
            self.assertFalse(plain.stderr)
            self.assertIn("slim_unchanged", debug.stderr)
            self.assertNotIn(sentinel, debug.stderr)
        for name in ("/", f"../{sentinel}/", f"/{sentinel}/", f"file:///path?{sentinel}"):
            payload = {"cwd": str(self.cwd), "tool_input": {"path": name}}
            proc = invoke_script(CODEX, payload=payload, IMGSKIM_DEBUG="1")
            self.assertFalse(proc.stdout)
            self.assertIn("codex_skip_", proc.stderr)
            self.assertNotIn(sentinel, proc.stderr)
        for mime in ({"secret": sentinel}, "image/" + sentinel, [sentinel], f"data:{sentinel}"):
            payload = {
                "tool_input": {"file_path": "x.png"},
                "tool_response": {"type": "image", "file": {"type": mime, "base64": sentinel}},
            }
            proc = invoke_script(READ, payload=payload, IMGSKIM_DEBUG="1")
            self.assertIn("claude_read_skip_unknown_mime", proc.stderr)
            self.assertFalse(proc.stdout)
            self.assertNotIn(sentinel, proc.stderr)
        self.assertNotIn(sentinel, json.dumps(imgskim_common.read_stats()))

"""异常 Hook 载荷与诊断脱敏回归。"""

import json
import os
import struct
import zlib
from pathlib import Path
from unittest import skipUnless

from test_contracts import CLI, CODEX, HAS_WEBP, MCP, READ, IsolatedCase, b64, imgskim_common, invoke_script, make_png
from test_images import CORNERS, oriented_jpeg


class ProtocolTests(IsolatedCase):
    def test_offload_data_urls_are_saved_or_redacted_in_single_and_mixed_responses(self):
        raw = make_png(32, 16)
        data = b64(raw)
        block = {"type": "image", "source": {"type": "url", "url": f" DaTa:image/png;BASE64,{data}"}}
        native = {"type": "image", "data": data, "mimeType": "image/png"}
        reference = {"type": "image", "source": {"type": "file", "file_id": "file_example"}}
        for content in ([block], [native, block, reference]):
            payload = {"tool_response": {"content": content, "isError": False}}
            self.assertFalse(invoke_script(MCP, payload=payload).stdout)
            for cache in (self.cache_dir, self.local_png):
                proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload", IMGSKIM_CACHE_DIR=str(cache))
                self.assertNotIn(data, proc.stdout + proc.stderr)
                updated = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]["content"]
                if len(content) > 1:
                    self.assertEqual(updated.pop(), reference)
                for notice in updated:
                    self.assertEqual(notice["type"], "text")
                    if cache == self.cache_dir:
                        path = Path(notice["text"].split("至 ")[1][:-1])
                        self.assertEqual(path.read_bytes(), raw)
                    else:
                        self.assertIn("失败", notice["text"])
        for url in ("data:image/png;base64,SECRET?", "data:image/png,SECRET", "data:text/plain;base64,SECRET"):
            payload = {"tool_response": [{"type": "image", "source": {"type": "url", "url": url}}]}
            proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload")
            self.assertNotIn("SECRET", proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]["type"], "text")

    def test_offload_references_are_not_inline_images(self):
        refs = [
            {"type": "image", "source": {"type": "url", "url": "https://example.invalid/test.png"}},
            {"type": "image", "source": {"type": "file", "file_id": "file_test"}},
        ]
        env = {"IMGSKIM_MCP_MODE": "offload", "IMGSKIM_STATS": "1"}
        for response in (refs, {"content": refs, "isError": False}):
            self.assertFalse(invoke_script(MCP, payload={"tool_response": response}, **env).stdout)
        self.assertFalse(self.cache_dir.exists())
        for bad in (dict(refs[0], data="SECRET"), dict(refs[1], source=dict(refs[1]["source"], data="SECRET"))):
            proc = invoke_script(MCP, payload={"tool_response": [bad]}, **env)
            self.assertNotIn("SECRET", proc.stdout)
            self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]["type"], "text")

    def test_offload_redacts_disguised_and_conflicting_references(self):
        data = b64(make_png(32, 16))
        url = "data:image/png;base64," + data
        sources = [
            {"type": "url", "url": "\x01" + url},
            {"type": "url", "url": "da\tta" + url[4:]},
            {"type": "url", "url": "da\r\nta" + url[4:]},
            {"type": "file", "file_id": url},
            {"type": "file", "file_id": "da\tta" + url[4:]},
            {"type": "file", "file_id": "file_ok", "url": url},
            {"type": "url", "url": "https://example.invalid/x", "file_id": url},
            {"type": "url", "url": url, "file_id": "file_ok"},
            {"type": "url", "url": "file:///tmp/image.png"},
        ]
        images = [{"type": "image", "source": source} for source in sources]
        native = {"type": "image", "mimeType": "image/png", "data": data}
        refs = [
            {"type": "image", "source": {"type": "url", "url": "HTTP://example.invalid/a?b=1"}},
            {"type": "image", "source": {"type": "file", "file_id": "file_example"}},
        ]
        for blocks in ([images[0]], [*images, native, *refs]):
            payload = {"tool_response": blocks}
            proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload")
            self.assertTrue(proc.stdout)
            self.assertNotIn(data, proc.stdout + proc.stderr)
            updated = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]
            for block in updated[: len(images)]:
                self.assertEqual(block["type"], "text")
                self.assertIn("无法落盘", block["text"])
            if len(blocks) > 1:
                self.assertIn("已保存至", updated[len(images)]["text"])
                self.assertEqual(updated[-2:], refs)

    def test_offload_accepts_folded_base64_before_threshold_and_rejects_other_characters(self):
        raw = make_png(320, 100)
        data = b64(raw)
        folded = "\r\n".join(data[i : i + 76] for i in range(0, len(data), 76))
        images = [
            {"type": "image", "source": {"type": "url", "url": "data:image/png;base64," + folded}},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": folded}},
            {"type": "image", "mimeType": "image/png", "data": folded},
        ]
        invalid = [dict(images[-1], data=folded + suffix) for suffix in ("?", "\x01", "\u00a0")]
        payload = {"tool_response": [*images, *invalid, dict(images[-1], data=" \t\r\n")]}
        proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload", IMGSKIM_MCP_MIN_B64=str(len(data) + 1))
        updated = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]
        for block in updated[:3]:
            self.assertIn("已保存至", block["text"])
            self.assertEqual(Path(block["text"].split("至 ")[1][:-1]).read_bytes(), raw)
        for block in updated[3:]:
            self.assertIn("无法落盘", block["text"])
        self.assertNotIn(data[:76], proc.stdout + proc.stderr)
        # shrink 同样接受折行，但不改写 URL、非法字符和纯空白块。
        self.assertFalse(invoke_script(MCP, payload=payload, IMGSKIM_MCP_MIN_B64=str(len(data) + 1)).stdout)
        if HAS_WEBP:
            proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MIN_B64=str(len(data)))
            shrunk = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]
            self.assertEqual(shrunk[0], images[0])
            self.assertEqual(shrunk[1]["source"]["media_type"], "image/webp")
            self.assertEqual(shrunk[2]["mimeType"], "image/webp")
            self.assertEqual(shrunk[1]["source"]["data"], shrunk[2]["data"])
            self.assertEqual(shrunk[3:], payload["tool_response"][3:])

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_mcp_ignores_temporary_directory_keywords(self):
        block = {"type": "image", "mimeType": "image/png", "data": b64(self.png_bytes)}
        for executable in ("", str(CLI)):
            outputs = []
            for name in ("normal", "review"):
                folder = self.root / name
                folder.mkdir(exist_ok=True)
                proc = invoke_script(
                    MCP, payload={"tool_response": [block]}, TMPDIR=str(folder), IMGSKIM_BIN=executable
                )
                self.assertTrue(proc.stdout)
                outputs.append(proc.stdout)
            self.assertEqual(*outputs)

    def test_read_can_skip_small_jpeg_using_header_dimensions(self):
        file = {"type": "image/jpeg", "base64": b64(CORNERS)}
        payload = {"tool_input": {"file_path": "test.jpg"}, "tool_response": {"type": "image", "file": file}}
        proc = invoke_script(READ, payload=payload, IMGSKIM_DEBUG="1")
        self.assertFalse(proc.stdout)
        self.assertIn("claude_read_skip_small_lossy", proc.stderr)
        self.assertFalse(self.cache_dir.exists())

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_read_does_not_skip_mislabeled_png_or_underreported_jpeg(self):
        for data, w, h in ((make_png(800, 600, compression=1), 800, 600), (oriented_jpeg(1), 32, 16)):
            file = {
                "type": "image/jpeg",
                "base64": b64(data),
                "originalSize": min(8000, len(data)),
                "dimensions": {"originalWidth": w, "originalHeight": h},
            }
            payload = {"tool_input": {"file_path": "test.jpg"}, "tool_response": {"type": "image", "file": file}}
            proc = invoke_script(READ, payload=payload)
            self.assertTrue(proc.stdout)
            updated = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]["file"]
            self.assertEqual(updated["type"], "image/webp")

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_mcp_custom_threshold_replaces_the_binary_skip_for_small_jpegs(self):
        # 约 60 KB 的合法 JPEG，尺寸无需缩放，注释段使压缩收益稳定超过 5%。
        raw = CORNERS[:2] + b"\xff\xfe\xea\x62" + bytes(60000) + CORNERS[2:]
        image = {"type": "image", "mimeType": "image/jpeg", "data": b64(raw)}
        payload = {"tool_response": [image], "tool_name": "mcp__computer__screenshot"}
        self.assertFalse(invoke_script(MCP, payload=payload).stdout)
        limit = len(image["data"])
        self.assertFalse(invoke_script(MCP, payload=payload, IMGSKIM_MCP_MIN_B64=str(limit + 1)).stdout)
        for executable in ("", str(CLI)):
            proc = invoke_script(MCP, payload=payload, IMGSKIM_BIN=executable, IMGSKIM_MCP_MIN_B64=str(limit))
            block = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"][0]
            self.assertEqual(block["mimeType"], "image/webp")
            self.assertLess(len(block["data"]), limit * 0.95)

    def test_unknown_siblings_do_not_leak_through_offload_or_change_stats_in_shrink(self):
        block = {"type": "image", "mimeType": "image/png", "data": b64(self.png_bytes)}
        other = {"type": "text", "text": "保留说明"}
        content = [block, {"type": ["unknown"], "text": "SENSITIVE"}, None, other]
        payload = {"tool_response": {"content": content, "isError": False}}
        os.environ["IMGSKIM_STATS"] = "1"
        self.assertFalse(invoke_script(MCP, payload=payload).stdout)
        self.assertEqual(imgskim_common.read_stats()["total_runs"], 0)
        proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload")
        self.assertNotIn("SENSITIVE", proc.stdout)
        self.assertNotIn(block["data"], proc.stdout)
        result = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]
        self.assertFalse(result["isError"])
        self.assertEqual([b["type"] for b in result["content"]], ["text"] * 4)
        self.assertEqual(result["content"][-1], other)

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

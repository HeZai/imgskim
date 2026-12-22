"""三端版本化契约测试与 10 组功能/安全/性能/安装回归测试。"""

import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import imgskim_common  # noqa: E402
import imgskim_core  # noqa: E402
import imgskim_hook  # noqa: E402
import imgskim_setup  # noqa: E402

CLI = ROOT / "bin" / "imgskim"
MCP = ROOT / "hooks/claude/shrink_mcp_image.py"
READ = ROOT / "hooks/claude/shrink_read_image.py"
CODEX = ROOT / "hooks/codex/shrink_view_image.py"
AGY = ROOT / "hooks/agy/image_guard.py"
GUARD = ROOT / "hooks/shared/guard_fullpage.py"
FIXTURES = ROOT / "tests/fixtures/contracts/v1"
HAS_WEBP = bool(imgskim_core.find_cwebp())


def make_png(width=1600, height=180):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    pixels = (b"\0" + b"\x10\x80\xf0" * width) * height
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels, 0)) + chunk(b"IEND", b"")
    )


def b64(data):
    return base64.b64encode(data).decode("ascii")


def invoke_script(script, *args, payload=None, check=True, **env):
    stdin_text = None if payload is None else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(script), *(str(a) for a in args)],
        input=stdin_text,
        env={**os.environ, **env},
        text=True,
        capture_output=True,
        timeout=25,
        check=check,
    )
    return proc


def substitute_placeholders(obj, mapping):
    if isinstance(obj, str):
        for k, v in mapping.items():
            obj = obj.replace(k, v)
        return obj
    if isinstance(obj, list):
        return [substitute_placeholders(i, mapping) for i in obj]
    if isinstance(obj, dict):
        return {k: substitute_placeholders(v, mapping) for k, v in obj.items()}
    return obj


class ContractAndRegressionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="isk-reg-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        self.cache_dir = self.root / "cache"
        env = patch.dict(
            os.environ,
            {
                "HOME": str(self.root / "home"),
                "TMPDIR": str(self.root),
                "PATH": os.environ["PATH"],
                "IMGSKIM_CACHE_DIR": str(self.cache_dir),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            clear=True,
        )
        (self.root / "home").mkdir()
        env.start()
        self.addCleanup(env.stop)
        self.png_bytes = make_png()
        self.local_png = self.cwd / "screen.png"
        self.local_png.write_bytes(self.png_bytes)

    # --- Group 1: Versioned 3-agent contract fixtures ---
    def test_contract_fixtures_v1(self):
        placeholders = {
            "{{CWD}}": str(self.cwd),
            "{{LOCAL_PNG}}": "screen.png",
            "{{LOCAL_PNG_ABS}}": str(self.local_png),
            "{{PNG_B64}}": b64(self.png_bytes),
        }
        for fixture_path in sorted(FIXTURES.glob("*.json")):
            spec = json.loads(fixture_path.read_text(encoding="utf-8"))
            self.assertEqual(spec["schema_version"], "1.0")
            self.assertTrue(spec["source"])
            hook_script = ROOT / spec["hook"]
            self.assertTrue(hook_script.is_file())

            for case in spec["cases"]:
                if case.get("requires_webp") and not HAS_WEBP:
                    continue
                with self.subTest(fixture=fixture_path.name, case=case["name"]):
                    payload = substitute_placeholders(case["input"], placeholders)
                    extra_env = case.get("env") or {}
                    proc = invoke_script(hook_script, payload=payload, **extra_env)
                    out = json.loads(proc.stdout) if proc.stdout.strip() else {}

                    if case.get("expect_empty"):
                        self.assertEqual(out, {})
                    if "expect_event" in case:
                        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], case["expect_event"])
                    if "expect_decision" in case:
                        if "hookSpecificOutput" in out:
                            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], case["expect_decision"])
                        else:
                            self.assertEqual(out["decision"], case["expect_decision"])
                    if case.get("expect_updated_input_has_path"):
                        updated_path = out["hookSpecificOutput"]["updatedInput"]["path"]
                        self.assertTrue(Path(updated_path).is_file())
                    if "expect_mime" in case:
                        self.assertEqual(
                            out["hookSpecificOutput"]["updatedToolOutput"]["file"]["type"], case["expect_mime"]
                        )
                    if case.get("expect_is_dict_response"):
                        self.assertIsInstance(out["hookSpecificOutput"]["updatedToolOutput"], dict)
                    if "expect_first_media_type" in case:
                        first = out["hookSpecificOutput"]["updatedToolOutput"]["content"][0]
                        self.assertEqual(first["source"]["media_type"], case["expect_first_media_type"])
                    if "expect_resolution" in case:
                        self.assertEqual(out["overwrite"]["ImageOptions"]["MediaResolution"], case["expect_resolution"])
                    if "expect_preserved_option" in case:
                        k, v = case["expect_preserved_option"]
                        self.assertEqual(out["overwrite"]["ImageOptions"][k], v)
                    if case.get("expect_no_overwrite"):
                        self.assertNotIn("overwrite", out)
                    if case.get("expect_additional_context"):
                        self.assertIn("additionalContext", out["hookSpecificOutput"])
                        self.assertNotIn("permissionDecision", out["hookSpecificOutput"])

    # --- Group 2: Codex boundaries, remote, review_only, symlink escape ---
    def test_codex_rejects_out_of_cwd_and_symlink_escape(self):
        outside = self.root / "outside.png"
        outside.write_bytes(self.png_bytes)
        escape_link = self.cwd / "escape.png"
        escape_link.symlink_to(outside)

        for target in (str(outside), "../outside.png", "escape.png", "file://" + str(self.local_png)):
            proc = invoke_script(CODEX, payload={"cwd": str(self.cwd), "tool_input": {"path": target}})
            self.assertEqual(proc.stdout.strip(), "", f"不应改写越界或远程目标：{target}")

        # 确认未生成任何缓存副本
        self.assertFalse(self.cache_dir.exists())

    def test_codex_tool_target_is_remote_skips_before_path_or_transcode(self):
        import importlib.util
        import io

        spec = importlib.util.spec_from_file_location("shrink_view_image", str(CODEX))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 本地恰好存在同名文件（相对路径与绝对路径），但 tool_target_is_remote=true 时不调用转码、不产生副本与输出
        for path_arg in ("screen.png", str(self.local_png)):
            payload = {
                "cwd": str(self.cwd),
                "tool_target_is_remote": True,
                "tool_input": {"path": path_arg},
            }
            stdout_buf = io.StringIO()
            with patch.object(mod, "run_imgskim") as mock_run:
                with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                    with patch.object(sys, "stdout", stdout_buf):
                        mod.main()
                mock_run.assert_not_called()
            self.assertEqual(stdout_buf.getvalue(), "")

            proc = invoke_script(CODEX, payload=payload)
            self.assertEqual(proc.stdout, "")
        self.assertFalse(self.cache_dir.exists())

    # --- Group 3: AGY shared rules, keyword boundary, preview != review ---
    def test_keyword_boundary_across_cli_and_agy(self):
        self.assertFalse(imgskim_common.matches_keywords("/tmp/preview.png", imgskim_common.DEFAULT_DETAIL_KEYWORDS))
        self.assertFalse(
            imgskim_common.matches_keywords("/tmp/indifferent.png", imgskim_common.DEFAULT_DETAIL_KEYWORDS)
        )
        self.assertTrue(imgskim_common.matches_keywords("/tmp/code_review.png", imgskim_common.DEFAULT_DETAIL_KEYWORDS))
        self.assertTrue(imgskim_common.matches_keywords("/tmp/review2.png", imgskim_common.DEFAULT_DETAIL_KEYWORDS))

        # 软链接目标命中关键词与 .orig. 旁路在 AGY 下同样生效
        grid_target = self.cwd / "contact_sheet.png"
        grid_target.write_bytes(self.png_bytes)
        link_to_grid = self.cwd / "plain.png"
        link_to_grid.symlink_to(grid_target)
        out = json.loads(invoke_script(AGY, payload={"toolCall": {"args": {"Path": str(link_to_grid)}}}).stdout)
        self.assertEqual(out["overwrite"]["ImageOptions"]["MediaResolution"], "medium")

        orig_target = self.cwd / "master.orig.png"
        orig_target.write_bytes(self.png_bytes)
        link_to_orig = self.cwd / "alias.png"
        link_to_orig.symlink_to(orig_target)
        out2 = json.loads(invoke_script(AGY, payload={"toolCall": {"args": {"Path": str(link_to_orig)}}}).stdout)
        self.assertNotIn("overwrite", out2)

        # AGY 独立覆盖变量 IMGSKIM_AGY_MEDIUM_KEYWORDS 与 IMGSKIM_EXTRA_KEYWORDS
        out3 = json.loads(
            invoke_script(
                AGY,
                payload={"toolCall": {"args": {"Path": "/tmp/custom_chart.png"}}},
                IMGSKIM_AGY_MEDIUM_KEYWORDS="blueprint",
                IMGSKIM_EXTRA_KEYWORDS="chart",
            ).stdout
        )
        self.assertEqual(out3["overwrite"]["ImageOptions"]["MediaResolution"], "medium")

    # --- Group 5: In-process reuse + IMGSKIM_BIN override + multi-image MCP concurrency ---
    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_inprocess_default_and_imgskim_bin_override(self):
        with patch.object(imgskim_hook, "_run_external_imgskim") as ext_mock:
            res = imgskim_hook.run_imgskim(str(self.local_png))
            self.assertIsNotNone(res)
            self.assertTrue(res["changed"])
            ext_mock.assert_not_called()

        with patch.dict(os.environ, IMGSKIM_BIN="/usr/bin/false"):
            self.assertIsNone(imgskim_hook.run_imgskim(str(self.local_png)))

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_mcp_multi_image_concurrency_preserves_order_and_fallback(self):
        img1 = make_png(1400, 160)
        img2 = make_png(1500, 180)
        blocks = [
            {"type": "text", "text": "first"},
            {"type": "image", "data": b64(img1), "mimeType": "image/png"},
            {"type": "image", "data": "!!!invalid-base64!!!", "mimeType": "image/png"},
            {"type": "image", "data": b64(img2), "mimeType": "image/png"},
        ]
        payload = {"tool_name": "mcp__computer__batch", "tool_response": {"content": blocks}}
        proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MIN_B64="0", IMGSKIM_MCP_CONCURRENCY="3")
        updated = json.loads(proc.stdout)["hookSpecificOutput"]["updatedToolOutput"]["content"]
        self.assertEqual(updated[0], blocks[0])
        self.assertEqual(updated[1]["mimeType"], "image/webp")
        self.assertEqual(updated[2], blocks[2])
        self.assertEqual(updated[3]["mimeType"], "image/webp")

        # computer 工具保持原始像素尺寸
        for idx, expected_dims in ((1, (1400, 160)), (3, (1500, 180))):
            tmp = self.root / f"out-{idx}.webp"
            tmp.write_bytes(base64.b64decode(updated[idx]["data"]))
            self.assertEqual(imgskim_core.read_dims_fast(tmp), expected_dims)

    # --- Group 6: FFmpeg hardening, header validation, bounded cache scan, explicit clean, bypass ---
    def test_invalid_image_header_rejected_and_ffmpeg_command_hardened(self):
        fake = self.cwd / "playlist.png"
        fake.write_text("#EXTM3U\nhttps://attacker.example/secret\n", encoding="utf-8")
        res = imgskim_core.slim_image(str(fake))
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "invalid_image")

        cmd = imgskim_core.build_ffmpeg_command(
            "/usr/bin/ffmpeg", "/tmp/a.png", "/tmp/b.webp", "png", (1600, 900), 1280, 78
        )
        self.assertIn("-nostdin", cmd)
        self.assertIn("-protocol_whitelist", cmd)
        self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")
        self.assertEqual(cmd[cmd.index("-f") + 1], "png_pipe")

    def test_bounded_cache_scan_makes_forward_progress(self):
        cache = imgskim_common.private_cache()
        old_time = time.time() - 48 * 3600
        # 混入无关文件、6 个新鲜受管文件与 4 个过期受管文件
        unrelated_files = []
        for i in range(4):
            p = cache / f"note-{i}.txt"
            p.write_bytes(b"unrelated")
            os.utime(p, (old_time, old_time))
            unrelated_files.append(p)
        fresh_files = []
        stale_files = []
        for i in range(6):
            p = cache / f"skim-{i:016x}.webp"
            p.write_bytes(b"fresh")
            fresh_files.append(p)
        for i in range(6, 10):
            p = cache / f"skim-{i:016x}.webp"
            p.write_bytes(b"stale")
            os.utime(p, (old_time, old_time))
            stale_files.append(p)

        real_scandir = os.scandir
        per_call_stats = []

        class CountingEntry:
            def __init__(self, inner, counter):
                self._inner = inner
                self._counter = counter
                self.name = inner.name
                self.path = inner.path

            def stat(self, *, follow_symlinks=True):
                self._counter["count"] += 1
                self._counter["names"].append(self.name)
                return self._inner.stat(follow_symlinks=follow_symlinks)

        class CountingScandir:
            def __init__(self, path, counter):
                self._cm = real_scandir(path)
                self._counter = counter

            def __enter__(self):
                return (CountingEntry(e, self._counter) for e in self._cm.__enter__())

            def __exit__(self, *exc):
                return self._cm.__exit__(*exc)

        with patch.dict(
            os.environ, IMGSKIM_CACHE_CLEANUP="1", IMGSKIM_CACHE_TTL_HOURS="24", IMGSKIM_CACHE_SCAN_LIMIT="3"
        ):
            for _ in range(6):
                counter = {"count": 0, "names": []}
                with patch.object(imgskim_common.os, "scandir", side_effect=lambda p, c=counter: CountingScandir(p, c)):
                    imgskim_common.cleanup_cache(cache)
                per_call_stats.append(counter)

        # 每次调用的 stat() 次数严格受限于 IMGSKIM_CACHE_SCAN_LIMIT=3，且不会对无关文件执行 stat()
        for counter in per_call_stats:
            self.assertLessEqual(counter["count"], 3)
            for name in counter["names"]:
                self.assertFalse(name.startswith("note-"))

        for p in stale_files:
            self.assertFalse(p.exists(), f"过期文件应在多轮有界 stat 扫描后被清理：{p.name}")
        for p in fresh_files + unrelated_files:
            self.assertTrue(p.exists())

    def test_cache_status_explicit_clean_and_env_bypass(self):
        cache = imgskim_common.private_cache()
        managed = cache / ("skim-" + "a" * 16 + ".webp")
        unrelated = cache / "keep.png"
        link = cache / ("skim-" + "b" * 16 + ".webp")
        managed.write_bytes(b"12345")
        unrelated.write_bytes(b"original")
        link.symlink_to(unrelated)

        status = json.loads(invoke_script(CLI, "--cache-status", "--json").stdout)
        self.assertEqual(status["managed_files"], 1)
        self.assertEqual(status["other_entries"], 2)

        cleaned = json.loads(invoke_script(CLI, "--cache-clean", "--all", "--json").stdout)
        self.assertEqual(cleaned["removed_files"], 1)
        self.assertFalse(managed.exists())
        self.assertTrue(unrelated.exists() and link.is_symlink())

        bypassed = json.loads(invoke_script(CLI, self.local_png, "--json", IMGSKIM_BYPASS="1").stdout)
        self.assertEqual(bypassed["reason"], "env_bypass")

    def test_default_cache_prefers_user_private_dir_over_shared_tmp(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("IMGSKIM_CACHE_DIR", None)
            os.environ["XDG_CACHE_HOME"] = str(self.root / "xdg")
            cache = imgskim_common.private_cache()
            self.assertTrue(str(cache).startswith(str(self.root / "xdg")))

    def test_mcp_offload_runs_cleanup_once_per_batch(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("shrink_mcp_image", str(MCP))
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, IMGSKIM_MCP_MODE="offload", IMGSKIM_BIN="/usr/bin/false"):
            spec.loader.exec_module(mod)
            blocks = [
                {"type": "image", "data": b64(make_png(8, 8)), "mimeType": "image/png"},
                {"type": "image", "data": b64(make_png(10, 10)), "mimeType": "image/png"},
            ]
            with patch.object(mod, "cleanup_cache") as mock_clean:
                mod.process_blocks(blocks, False, time.monotonic() + 10)
                self.assertEqual(mock_clean.call_count, 1)

    # --- Group 7: Installer, examples without hardcoded /usr/bin/python3, init/uninstall ---
    def test_examples_have_no_hardcoded_python_path(self):
        for example in (ROOT / "examples").glob("*.json"):
            text = example.read_text(encoding="utf-8")
            self.assertNotIn("/usr/bin/python3", text, f"{example.name} 不应硬编码 /usr/bin/python3")

    def test_init_uninstall_idempotent_with_backup_in_isolated_home(self):
        iso_home = self.root / "iso_home"
        claude_cfg = iso_home / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "theme": "dark",
                    "hooks": {
                        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user"}]}]
                    },
                }
            ),
            encoding="utf-8",
        )

        # dry-run 不写入文件
        dry = imgskim_setup.init_agent_hooks("all", repo_root=ROOT, home_dir=iso_home, dry_run=True)
        self.assertTrue(all(item["changed"] for item in dry))
        self.assertFalse((iso_home / ".codex" / "hooks.json").exists())

        # 首次 init 写入并生成备份，保留用户已有配置
        first = imgskim_setup.init_agent_hooks("all", repo_root=ROOT, home_dir=iso_home, dry_run=False)
        self.assertTrue(all(item["changed"] for item in first))
        claude_item = next(i for i in first if i["agent"] == "claude")
        self.assertTrue(Path(claude_item["backup"]).is_file())
        merged = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["hooks"]["PreToolUse"][0]["matcher"], "Bash")

        # 二次 init 幂等，不重复追加
        second = imgskim_setup.init_agent_hooks("all", repo_root=ROOT, home_dir=iso_home, dry_run=False)
        self.assertTrue(all(not item["changed"] for item in second))

        # uninstall 仅移除 imgskim Hook，保留用户配置
        removed = imgskim_setup.uninstall_agent_hooks("all", home_dir=iso_home, dry_run=False)
        self.assertTrue(all(item["changed"] for item in removed))
        after = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(after["theme"], "dark")
        self.assertEqual(len(after["hooks"]["PreToolUse"]), 1)
        self.assertEqual(after["hooks"]["PreToolUse"][0]["matcher"], "Bash")

    def test_install_sh_dry_run_and_uninstall(self):
        repo = self.root / "repo_copy"
        for d in ("bin", "lib", "hooks", "scripts", "examples"):
            shutil.copytree(ROOT / d, repo / d)
        install = repo / "scripts/install.sh"
        target = Path(os.environ["HOME"]) / ".local/bin/imgskim"

        subprocess.run(["bash", str(install), "--dry-run"], check=True, capture_output=True)
        self.assertFalse(target.exists())

        subprocess.run(["bash", str(install)], check=True, capture_output=True)
        self.assertTrue(target.is_symlink())

        subprocess.run(["bash", str(install), "--uninstall"], check=True, capture_output=True)
        self.assertFalse(target.exists() or target.is_symlink())

    def test_non_posix_cache_degradation(self):
        with patch.object(imgskim_common, "_is_posix", return_value=False):
            cache = imgskim_common.private_cache()
            self.assertTrue(cache.is_dir())

    # --- Group 8: Doctor, numeric range validation, redacted debug ---
    def test_doctor_range_validation_and_redacted_debug(self):
        proc = invoke_script(CLI, "--doctor", "--json", check=False, AGENT_FULLPAGE_ACTION="warn")
        report = json.loads(proc.stdout)
        self.assertIn("python", report)
        self.assertIn("encoders", report)
        self.assertIn("AGENT_FULLPAGE_ACTION -> IMGSKIM_FULLPAGE_ACTION", report["deprecated_env"])

        for bad_args in (["--quality", "101", str(self.local_png)], ["--max-edge", "0", str(self.local_png)]):
            bad = invoke_script(CLI, *bad_args, check=False)
            self.assertNotEqual(bad.returncode, 0)

        debug_proc = invoke_script(CLI, self.root / "missing_secret_name.png", "--json", "--debug")
        parsed = json.loads(debug_proc.stdout)
        self.assertEqual(parsed["reason"], "missing")
        self.assertIn("[imgskim:debug]", debug_proc.stderr)
        self.assertNotIn(str(self.root), debug_proc.stderr)

    # --- Group 9: Local stats, batch mode, dry-run, output-dir, Linux HEIC fallback ---
    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_batch_dry_run_output_dir_and_optional_stats(self):
        sub = self.cwd / "batch"
        sub.mkdir()
        (sub / "a.png").write_bytes(make_png(1400, 150))
        (sub / "b.png").write_bytes(make_png(1500, 160))

        # 默认不采集统计
        invoke_script(CLI, sub / "a.png", "--json")
        self.assertEqual(json.loads(invoke_script(CLI, "--stats", "--json").stdout)["total_runs"], 0)

        # dry-run 不生成输出目录文件
        out_dir = self.root / "exported"
        dry = json.loads(invoke_script(CLI, sub, "--dry-run", "--output-dir", out_dir, "--json").stdout)
        self.assertEqual(dry["count"], 2)
        self.assertTrue(all(r["dry_run"] and r["would_encode"] for r in dry["results"]))
        self.assertFalse(out_dir.exists())

        # 启用统计并导出到安全输出目录
        batch = json.loads(invoke_script(CLI, sub, "--output-dir", out_dir, "--json", IMGSKIM_STATS="1").stdout)
        self.assertEqual(batch["count"], 2)
        self.assertTrue(all(r["changed"] for r in batch["results"]))
        self.assertTrue((out_dir / "a.webp").is_file())
        self.assertTrue((out_dir / "b.webp").is_file())

        stats = json.loads(invoke_script(CLI, "--stats", "--json", IMGSKIM_STATS="1").stdout)
        self.assertEqual(stats["changed_runs"], 2)
        self.assertGreater(stats["saved_bytes"], 0)
        # 确认统计文件中不含任何路径
        stats_raw = (imgskim_common.cache_dir_path() / "stats.json").read_text(encoding="utf-8")
        self.assertNotIn("a.png", stats_raw)
        self.assertNotIn(str(self.cwd), stats_raw)

    def test_linux_heic_without_sips_returns_unsupported_format(self):
        heic = self.cwd / "photo.heic"
        heic.write_bytes(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic")
        with patch.object(imgskim_core, "find_sips", return_value=None):
            res = imgskim_core.slim_image(str(heic))
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "unsupported_format")

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_output_dir_never_overwrites_or_deletes_originals_or_existing(self):
        # 1. 同目录同后缀：先生成一张 2000px 宽的真实 .webp，再以原目录作为 --output-dir 压缩
        src_png = self.cwd / "wide.png"
        src_png.write_bytes(make_png(2000, 180))
        same_dir = self.root / "same_dir"
        same_dir.mkdir()
        seed = json.loads(invoke_script(CLI, src_png, "--no-resize", "--output-dir", same_dir, "--json").stdout)
        self.assertTrue(seed["changed"])
        same_webp = Path(seed["path"])
        orig_same_bytes = same_webp.read_bytes()

        res_same = json.loads(
            invoke_script(CLI, same_webp, "--min-bytes", "0", "--output-dir", same_dir, "--json").stdout
        )
        self.assertTrue(res_same["changed"])
        self.assertNotEqual(Path(res_same["path"]), same_webp)
        self.assertEqual(same_webp.read_bytes(), orig_same_bytes)

        # 2. 不同目录同名：两个目录都有 dup.png，导出到同一 --output-dir 时互不覆盖
        d1 = self.root / "dir1"
        d2 = self.root / "dir2"
        d1.mkdir()
        d2.mkdir()
        (d1 / "dup.png").write_bytes(make_png(1400, 140))
        (d2 / "dup.png").write_bytes(make_png(1600, 200))
        dup_out = self.root / "dup_out"
        batch = json.loads(invoke_script(CLI, d1 / "dup.png", d2 / "dup.png", "--output-dir", dup_out, "--json").stdout)
        self.assertEqual(batch["count"], 2)
        p1 = Path(batch["results"][0]["path"])
        p2 = Path(batch["results"][1]["path"])
        self.assertTrue(batch["results"][0]["changed"] and batch["results"][1]["changed"])
        self.assertNotEqual(p1, p2)
        self.assertTrue(p1.is_file() and p2.is_file())
        self.assertEqual(imgskim_core.read_dims_fast(p1), (1280, 128))
        self.assertEqual(imgskim_core.read_dims_fast(p2), (1280, 160))

        # 3. 预存目标文件：原有字节绝不被覆盖
        pre_out = self.root / "pre_out"
        pre_out.mkdir()
        pre_target = pre_out / "screen.webp"
        pre_bytes = b"preexisting-user-bytes-must-not-change"
        pre_target.write_bytes(pre_bytes)
        res_pre = json.loads(invoke_script(CLI, self.local_png, "--output-dir", pre_out, "--json").stdout)
        self.assertTrue(res_pre["changed"])
        self.assertNotEqual(Path(res_pre["path"]), pre_target)
        self.assertEqual(pre_target.read_bytes(), pre_bytes)

        # 4. no_gain 场景（同目录同后缀原图 + 预存目标）：绝不删除或覆盖原文件/已有文件
        small_src = self.cwd / "small.png"
        small_src.write_bytes(make_png(200, 120))
        no_gain_dir = self.root / "no_gain_dir"
        small_webp_res = json.loads(
            invoke_script(CLI, small_src, "--no-resize", "--output-dir", no_gain_dir, "--json").stdout
        )
        self.assertTrue(small_webp_res["changed"])
        small_webp = Path(small_webp_res["path"])
        small_webp_bytes = small_webp.read_bytes()

        res_ng_same = json.loads(
            invoke_script(
                CLI, small_webp, "--no-resize", "--min-bytes", "0", "--output-dir", no_gain_dir, "--json"
            ).stdout
        )
        self.assertFalse(res_ng_same["changed"])
        self.assertEqual(res_ng_same["reason"], "no_gain")
        self.assertTrue(small_webp.is_file())
        self.assertEqual(small_webp.read_bytes(), small_webp_bytes)

        ng_pre_dir = self.root / "ng_pre_dir"
        ng_pre_dir.mkdir()
        ng_pre_target = ng_pre_dir / small_webp.name
        ng_pre_bytes = b"preexisting-no-gain-target"
        ng_pre_target.write_bytes(ng_pre_bytes)
        res_ng_pre = json.loads(
            invoke_script(
                CLI, small_webp, "--no-resize", "--min-bytes", "0", "--output-dir", ng_pre_dir, "--json"
            ).stdout
        )
        self.assertFalse(res_ng_pre["changed"])
        self.assertEqual(res_ng_pre["reason"], "no_gain")
        self.assertTrue(ng_pre_target.is_file())
        self.assertEqual(ng_pre_target.read_bytes(), ng_pre_bytes)

        # 5. 软链接输出目录仍被拒绝
        link_out = self.root / "link_out"
        link_out.symlink_to(pre_out, target_is_directory=True)
        res_link = json.loads(invoke_script(CLI, self.local_png, "--output-dir", link_out, "--json").stdout)
        self.assertFalse(res_link["changed"])
        self.assertEqual(res_link["reason"], "unsafe_output")

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_inline_stats_persist_for_read_and_concurrent_mcp_and_off_by_default(self):
        from concurrent.futures import ThreadPoolExecutor

        raw = make_png(1500, 160)
        read_payload = {
            "cwd": str(self.cwd),
            "tool_input": {"file_path": "screen.png"},
            "tool_response": {
                "type": "image",
                "file": {
                    "type": "image/png",
                    "base64": b64(raw),
                    "originalSize": len(raw),
                    "dimensions": {"originalWidth": 1500, "originalHeight": 160},
                },
            },
        }
        mcp_blocks = [
            {"type": "image", "data": b64(make_png(1400 + i * 20, 160)), "mimeType": "image/png"} for i in range(5)
        ]
        mcp_payload = {"tool_name": "mcp__browser__batch", "tool_response": {"content": mcp_blocks}}

        # 1. 默认关闭：Read 与 MCP 结束后均不产生统计文件
        read_out_off = json.loads(invoke_script(READ, payload=read_payload).stdout)
        self.assertEqual(read_out_off["hookSpecificOutput"]["updatedToolOutput"]["file"]["type"], "image/webp")
        mcp_out_off = json.loads(invoke_script(MCP, payload=mcp_payload, IMGSKIM_MCP_MIN_B64="0").stdout)
        self.assertEqual(len(mcp_out_off["hookSpecificOutput"]["updatedToolOutput"]["content"]), 5)
        stats_off = json.loads(invoke_script(CLI, "--stats", "--json").stdout)
        self.assertFalse(stats_off["enabled"])
        self.assertEqual(stats_off["total_runs"], 0)
        self.assertEqual(stats_off["changed_runs"], 0)
        self.assertFalse((imgskim_common.stats_dir_path() / "stats.json").exists())

        # 2. 启用 IMGSKIM_STATS=1：Read 结束后 --stats 可见
        invoke_script(READ, payload=read_payload, IMGSKIM_STATS="1")
        stats_after_read = json.loads(invoke_script(CLI, "--stats", "--json", IMGSKIM_STATS="1").stdout)
        self.assertTrue(stats_after_read["enabled"])
        self.assertEqual(stats_after_read["changed_runs"], 1)
        self.assertGreater(stats_after_read["saved_bytes"], 0)

        # 3. 启用 IMGSKIM_STATS=1：多图并发 MCP 结束后 --stats 完整累计不丢计数
        invoke_script(MCP, payload=mcp_payload, IMGSKIM_MCP_MIN_B64="0", IMGSKIM_MCP_CONCURRENCY="4", IMGSKIM_STATS="1")
        stats_after_mcp = json.loads(invoke_script(CLI, "--stats", "--json", IMGSKIM_STATS="1").stdout)
        self.assertEqual(stats_after_mcp["changed_runs"], 6)
        self.assertGreater(stats_after_mcp["saved_bytes"], stats_after_read["saved_bytes"])

        # 4. 多线程高并发直接写入 record_stats 不丢计数
        with patch.dict(os.environ, IMGSKIM_STATS="1"):

            def _bump(_):
                imgskim_common.record_stats({"changed": True, "orig_bytes": 1000, "new_bytes": 400, "encoder": "cwebp"})

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(_bump, range(40)))
            stats_final = imgskim_common.read_stats()
            self.assertEqual(stats_final["changed_runs"], 46)
            self.assertEqual(stats_final["total_runs"], 46)

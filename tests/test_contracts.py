"""三端版本化契约测试与 10 组功能/安全/性能/安装回归测试。"""

import base64
import importlib.util
import io
import json
import ntpath
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "tests"))

import imgskim_common  # noqa: E402
import imgskim_core  # noqa: E402
import imgskim_hook  # noqa: E402
import imgskim_setup  # noqa: E402
from png_samples import chart_png, code_png, make_png  # noqa: E402

CLI = ROOT / "bin" / "imgskim"
MCP = ROOT / "hooks/claude/shrink_mcp_image.py"
READ = ROOT / "hooks/claude/shrink_read_image.py"
CODEX = ROOT / "hooks/codex/shrink_view_image.py"
AGY = ROOT / "hooks/agy/image_guard.py"
GUARD = ROOT / "hooks/shared/guard_fullpage.py"
FIXTURES = ROOT / "tests/fixtures/contracts"
HAS_WEBP = bool(imgskim_core.find_cwebp())


def b64(data):
    return base64.b64encode(data).decode("ascii")


def invoke_script(script, *args, payload=None, check=True, cwd=None, **env):
    stdin_text = None if payload is None else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(script), *(str(a) for a in args)],
        input=stdin_text,
        cwd=cwd,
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


class IsolatedCase(unittest.TestCase):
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
                # Windows 子进程需要系统目录和可执行文件后缀，仍将用户文件限定在临时目录。
                **(
                    {key: os.environ[key] for key in ("SystemRoot", "PATHEXT", "PYTHONUTF8") if key in os.environ}
                    if os.name == "nt"
                    else {}
                ),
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


class ContractAndRegressionTests(IsolatedCase):
    # --- Group 1: Versioned 3-agent contract fixtures ---
    def test_contract_fixtures(self):
        placeholders = {
            "{{CWD}}": str(self.cwd),
            "{{OTHER_CWD}}": str(self.root / "home"),
            "{{LOCAL_PNG}}": "screen.png",
            "{{LOCAL_PNG_ABS}}": str(self.local_png),
            "{{PNG_B64}}": b64(self.png_bytes),
        }
        if os.name == "nt":
            (self.cwd / "subdir").mkdir()
            long_png = Path("\\\\?\\" + str(self.cwd)) / ("a" * 120) / ("b" * 120) / "screen.png"
            long_png.parent.mkdir(parents=True)
            long_png.write_bytes(self.png_bytes)
            self.assertGreater(len(str(long_png)), 260)
            placeholders["{{LONG_PNG}}"] = str(long_png)
        if HAS_WEBP:
            source = self.cwd / "wide.png"
            webp = self.cwd / "wide.webp"
            source.write_bytes(make_png(2560, 1440, compression=1))
            subprocess.run([imgskim_core.find_cwebp(), "-quiet", source, "-o", webp], check=True)
            self.assertLess(webp.stat().st_size, 200000)
            placeholders["{{WIDE_WEBP_B64}}"] = b64(webp.read_bytes())
        fixtures = sorted(FIXTURES.glob("v*/*.json"))
        self.assertTrue(fixtures, "未找到版本化 Hook 契约样例")
        for fixture_path in fixtures:
            spec = json.loads(fixture_path.read_text(encoding="utf-8"))
            version = fixture_path.parent.name
            self.assertRegex(version, r"^v[1-9]\d*$")
            self.assertEqual(spec["schema_version"], version[1:] + ".0", str(fixture_path))
            self.assertTrue(spec["source"])
            self.assertTrue(spec["cases"])
            hook_script = ROOT / spec["hook"]
            self.assertTrue(hook_script.is_file())

            for case in spec["cases"]:
                if case.get("requires_windows") and os.name != "nt":
                    continue
                if case.get("requires_webp") and not HAS_WEBP:
                    continue
                with self.subTest(fixture=str(fixture_path.relative_to(FIXTURES)), case=case["name"]):
                    payload = substitute_placeholders(case["input"], placeholders)
                    extra_env = case.get("env") or {}
                    proc = invoke_script(hook_script, payload=payload, **extra_env)
                    out = json.loads(proc.stdout) if proc.stdout.strip() else {}
                    output = out.get("hookSpecificOutput", {})

                    if case.get("expect_empty"):
                        self.assertEqual(out, {})
                        continue
                    if spec["agent"] == "agy":
                        expected = {"decision"} if case.get("expect_no_overwrite") else {"decision", "overwrite"}
                        self.assertEqual(set(out), expected)
                        if "overwrite" in out:
                            self.assertEqual(set(out["overwrite"]), {"ImageOptions"})
                    else:
                        self.assertEqual(set(out), {"hookSpecificOutput"})
                    result_key = case.get("expect_output_key", "updatedToolOutput")
                    if spec["agent"] in ("claude_read", "claude_mcp"):
                        self.assertEqual(set(output), {"hookEventName", result_key})
                        self.assertEqual(output["hookEventName"], "PostToolUse")
                    if spec["agent"] == "shared_fullpage_guard":
                        keys = (
                            {"additionalContext"}
                            if case.get("expect_additional_context")
                            else {"permissionDecision", "permissionDecisionReason"}
                        )
                        self.assertEqual(set(output), {"hookEventName", *keys})
                        self.assertEqual(output["hookEventName"], "PreToolUse")
                    if "expect_event" in case:
                        self.assertEqual(output["hookEventName"], case["expect_event"])
                    if "expect_decision" in case:
                        if "hookSpecificOutput" in out:
                            self.assertEqual(output["permissionDecision"], case["expect_decision"])
                        else:
                            self.assertEqual(out["decision"], case["expect_decision"])
                    if case.get("expect_decision") == "deny":
                        reason = output["permissionDecisionReason"]
                        self.assertIsInstance(reason, str)
                        self.assertTrue(reason.strip())
                    if case.get("expect_updated_input_has_path"):
                        self.assertEqual(set(output), {"hookEventName", "permissionDecision", "updatedInput"})
                        updated = output["updatedInput"]
                        self.assertTrue(Path(updated["path"]).is_file())
                        self.assertFalse(Path(updated["path"]).samefile(self.local_png))
                        self.assertEqual(updated, dict(payload["tool_input"], path=updated["path"]))
                    if "expect_mime" in case:
                        self.assertEqual(output["updatedToolOutput"]["file"]["type"], case["expect_mime"])
                    if "expect_dimensions" in case:
                        dimensions = output["updatedToolOutput"]["file"]["dimensions"]
                        for key, expected in case["expect_dimensions"].items():
                            self.assertIs(type(dimensions[key]), int)
                            self.assertEqual(dimensions[key], expected)
                    if "expect_first_type" in case:
                        response = output[result_key]
                        self.assertEqual(response[0]["type"], case["expect_first_type"])
                        if "expect_first_media_type" in case:
                            self.assertEqual(response[0]["mimeType"], case["expect_first_media_type"])
                        self.assertEqual(response[1:], payload["tool_response"][1:])
                    if "expect_is_dict_response" in case:
                        response = output[result_key]
                        original = payload["tool_response"]
                        if case["expect_is_dict_response"]:
                            self.assertIsInstance(response, dict)
                            self.assertIs(response["isError"], original["isError"])
                            response, original = response["content"], original["content"]
                        self.assertIsInstance(response, list)
                        self.assertEqual(response[0]["source"]["media_type"], case["expect_first_media_type"])
                        self.assertEqual(response[1:], original[1:])
                    if "expect_resolution" in case:
                        self.assertEqual(out["overwrite"]["ImageOptions"]["MediaResolution"], case["expect_resolution"])
                    if "expect_preserved_option" in case:
                        k, v = case["expect_preserved_option"]
                        self.assertEqual(out["overwrite"]["ImageOptions"][k], v)
                    if case.get("expect_no_overwrite"):
                        self.assertNotIn("overwrite", out)
                    if case.get("expect_additional_context"):
                        self.assertTrue(output["additionalContext"].strip())
                        self.assertNotIn("permissionDecision", output)

    # --- 第 2 组：Codex 本地路径、远程请求和审阅模式 ---
    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_codex_compresses_local_images_outside_cwd(self):
        outside = self.root / "附件 图片" / "outside.png"
        outside.parent.mkdir()
        outside.write_bytes(self.png_bytes)
        alias = self.cwd / "alias.png"
        alias.symlink_to(outside)
        for target in (str(outside), os.path.relpath(outside, self.cwd), alias.name):
            with self.subTest(target=target):
                payload = {"cwd": str(self.cwd), "tool_input": {"path": target}}
                output = invoke_script(CODEX, payload=payload).stdout
                self.assertTrue(output)
                result = json.loads(output)["hookSpecificOutput"]
                self.assertEqual(result["permissionDecision"], "allow")
                copy = Path(result["updatedInput"]["path"])
                self.assertLessEqual(copy.stat().st_size, len(self.png_bytes) * 0.95)
                self.assertEqual(outside.read_bytes(), self.png_bytes)

    def test_codex_remote_and_review_only_skip_before_transcode(self):
        spec = importlib.util.spec_from_file_location("shrink_view_image", str(CODEX))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 即使本地存在同名文件，也不能为远端调用或审阅请求启动转码。
        for flag, path_arg in (
            ("tool_target_is_remote", "screen.png"),
            ("tool_target_is_remote", str(self.local_png)),
            ("review_only", "screen.png"),
        ):
            payload = {"cwd": str(self.cwd), flag: True, "tool_input": {"path": path_arg}}
            stdout_buf = io.StringIO()
            with patch.object(imgskim_hook, "run_imgskim") as mock_run:
                with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                    with patch.object(sys, "stdout", stdout_buf):
                        mod.main()
                mock_run.assert_not_called()
            self.assertEqual(stdout_buf.getvalue(), "")

            proc = invoke_script(CODEX, payload=payload)
            self.assertEqual(proc.stdout, "")
        self.assertFalse(self.cache_dir.exists())

    def test_codex_transcodes_checked_target_even_if_alias_changes(self):
        spec = importlib.util.spec_from_file_location("shrink_view_image", str(CODEX))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        alias = self.cwd / "grid.png"
        alias.symlink_to(self.local_png)
        outside = self.root / "outside.png"
        outside.write_bytes(b"outside")
        payload = {"cwd": str(self.cwd), "tool_input": {"path": alias.name}}

        def transcode(path, **options):
            alias.unlink()
            alias.symlink_to(outside)
            self.assertEqual(Path(path).read_bytes(), self.png_bytes)
            self.assertEqual((options["max_edge"], options["quality"]), (2048, 85))

        with patch.object(imgskim_hook, "run_imgskim", side_effect=transcode) as run:
            with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                mod.main()
            run.assert_called_once()

    def test_codex_skips_invalid_paths_and_redacts_uris(self):
        for target in ("https://example.test/a.png?token=secret", "data:image/png;base64,secret", "bad\0name.png"):
            with self.subTest(target=target):
                payload = {"cwd": str(self.cwd), "tool_input": {"path": target}}
                proc = invoke_script(CODEX, payload=payload, IMGSKIM_DEBUG="1")
                self.assertEqual(proc.stdout, "")
                self.assertNotIn("secret", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)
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

    def test_agy_explicit_resolution_and_cwd_relative_alias(self):
        target = self.cwd / "grid.png"
        target.write_bytes(self.png_bytes)
        (self.cwd / "alias.png").symlink_to(target)
        args = {"Path": "alias.png", "ImageOptions": "invalid", "MediaResolution": "medium"}
        payload = {"cwd": str(self.cwd), "toolCall": {"name": "read_file", "args": args}}
        self.assertEqual(json.loads(invoke_script(AGY, payload=payload).stdout), {"decision": "allow"})
        args["MediaResolution"] = "  "
        out = json.loads(invoke_script(AGY, payload=payload).stdout)
        self.assertEqual(out["overwrite"]["ImageOptions"]["MediaResolution"], "medium")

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

    def test_cleanup_and_stats_previews_do_not_modify_files(self):
        cache = imgskim_common.private_cache()
        image = cache / f"mcp-{'a' * 32}.png"
        image.write_bytes(self.png_bytes)
        stats = cache / "stats.json"
        legacy = '{"total_runs":4,"changed_runs":0,"orig_bytes":0,"new_bytes":0,"saved_bytes":0,"by_encoder":{}}'
        stats.write_text(legacy)
        cursor = cache / ".cleanup-cursor"
        cursor.write_text("7")
        for action in (("--cache-clean", "--all"), ("--reset-stats",)):
            with self.subTest(action=action):
                result = json.loads(invoke_script(CLI, *action, "--dry-run", "--json").stdout)
                self.assertEqual(image.read_bytes(), self.png_bytes)
                self.assertEqual(stats.read_text(), legacy)
                self.assertEqual(cursor.read_text(), "7")
                self.assertTrue(result["dry_run"])
                if action[0] == "--cache-clean":
                    self.assertEqual(result["would_remove_files"], 1)
                    self.assertEqual(result["removed_files"], 0)
                else:
                    self.assertTrue(result["would_reset"])
                    self.assertFalse(result["reset"])
        self.assertTrue(json.loads(invoke_script(CLI, "--reset-stats", "--json").stdout)["reset"])
        self.assertFalse(stats.exists())

    def test_stats_reject_unsafe_directory_without_reading_or_deleting(self):
        directory = imgskim_common.stats_dir_path()
        directory.parent.mkdir()
        directory.symlink_to(self.cwd, target_is_directory=True)
        self.cwd.chmod(0o755)
        stats = self.cwd / "stats.json"
        stats.write_text('{"total_runs": 99}')
        for target in (directory, self.cwd):
            with self.subTest(target=target), patch.dict(os.environ, IMGSKIM_STATS_DIR=str(target)):
                self.assertEqual(imgskim_common.read_stats()["total_runs"], 0)
                proc = invoke_script(CLI, "--reset-stats", check=False)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(stats.read_text(), '{"total_runs": 99}')

    def test_invalid_ttl_never_shortens_retention(self):
        cache = imgskim_common.private_cache()
        image = cache / f"skim-{'b' * 16}.webp"
        image.write_bytes(b"old")
        stamp = time.time() - 48 * 3600
        os.utime(image, (stamp, stamp))
        for ttl in ("100000", "0", "invalid", ""):
            with self.subTest(ttl=ttl), patch.dict(os.environ, IMGSKIM_CACHE_TTL_HOURS=ttl, IMGSKIM_CACHE_CLEANUP="1"):
                self.assertEqual(imgskim_common.cleanup_cache(cache), 0)
                info = imgskim_common.cache_status()
                self.assertIsNone(info["ttl_hours"])
                self.assertEqual(info["expired_files"], 0)
                self.assertIn("IMGSKIM_CACHE_TTL_HOURS", info["ttl_error"])
                proc = invoke_script(CLI, "--cache-clean", check=False)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("IMGSKIM_CACHE_TTL_HOURS", proc.stderr)
                self.assertTrue(image.exists())
        invoke_script(CLI, "--cache-clean", "--ttl-hours", "24", IMGSKIM_CACHE_TTL_HOURS="invalid")
        self.assertFalse(image.exists())

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_batch_cleanup_preserves_all_inputs_including_aliases(self):
        cache = imgskim_common.private_cache()
        pending = cache / f"mcp-{'b' * 32}.png"
        linked = cache / f"mcp-{'c' * 32}.png"
        expired = cache / f"mcp-{'d' * 32}.png"
        stamp = time.time() - 48 * 3600
        for file in (pending, linked, expired):
            file.write_bytes(self.png_bytes)
            os.utime(file, (stamp, stamp))
        alias = self.cwd / "latest.png"
        alias.symlink_to(linked)
        proc = invoke_script(CLI, self.local_png, pending, alias, "--json", IMGSKIM_CACHE_CLEANUP="1")
        self.assertTrue(all(res["changed"] for res in json.loads(proc.stdout)["results"]))
        self.assertEqual(pending.read_bytes(), self.png_bytes)
        self.assertEqual(linked.read_bytes(), self.png_bytes)
        self.assertFalse(expired.exists())

    def test_mcp_offload_runs_cleanup_once_per_batch(self):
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

    def test_mcp_bypass_prevents_external_encoding_and_keeps_offload(self):
        encoder = self.root / "encoder"
        encoder.write_text('#!/bin/sh\ntouch "$HOME/encoder-called"\nexit 1\n')
        encoder.chmod(0o700)
        block = {"type": "image", "data": b64(self.png_bytes), "mimeType": "image/png"}
        payload = {"tool_response": [block]}
        with patch.dict(os.environ, IMGSKIM_BIN=str(encoder), IMGSKIM_BYPASS="1"):
            self.assertEqual(invoke_script(MCP, payload=payload).stdout, "")
            proc = invoke_script(MCP, payload=payload, IMGSKIM_MCP_MODE="offload")
        self.assertFalse((Path.home() / "encoder-called").exists())
        self.assertIn("图片已保存", proc.stdout)
        saved = next(imgskim_common.cache_dir_path().glob("mcp-*.png"))
        self.assertEqual(saved.read_bytes(), self.png_bytes)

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
        repo = self.root / """tool kit "$HOME" 'local'"""
        for d in ("bin", "lib", "hooks", "scripts", "examples"):
            shutil.copytree(ROOT / d, repo / d)
        install = repo / "scripts/install.sh"
        home = Path(os.environ["HOME"])
        target = home / ".local/bin/imgskim"
        configs = {home / spec["rel_config"]: spec["root_key"] for spec in imgskim_setup.AGENT_SPECS.values()}

        def run_install(*args):
            subprocess.run(["/bin/bash", str(install), "--init", "all", *args], check=True, capture_output=True)

        run_install("--dry-run")
        self.assertFalse(target.exists())
        self.assertFalse(any(config.exists() for config in configs))

        run_install()
        self.assertTrue(target.is_symlink())
        for config, key in configs.items():
            events = json.loads(config.read_text())[key]
            for groups in events.values():
                for group in groups:
                    for hook in group["hooks"]:
                        subprocess.run(
                            ["/bin/sh", "-c", hook["command"]], input="{}", text=True, capture_output=True, check=True
                        )

        run_install("--uninstall", "--dry-run")
        self.assertTrue(target.is_symlink())
        self.assertTrue(all(json.loads(config.read_text()) for config in configs))
        run_install("--uninstall")
        self.assertFalse(target.exists() or target.is_symlink())
        self.assertTrue(all(json.loads(config.read_text()) == {} for config in configs))

    def test_hook_upgrade_and_uninstall_only_match_installed_commands(self):
        config = Path.home() / ".codex/hooks.json"
        config.parent.mkdir()
        legacy = (ROOT / "examples/codex-hooks.json").read_text().replace("/path/to/imgskim", str(ROOT))
        data = json.loads(legacy.replace("python3 ", "/usr/bin/python3 "))
        groups = data["hooks"]["PreToolUse"]
        script = ROOT / "hooks/shared/guard_fullpage.py"
        user_hooks = [
            {"type": "command", "command": cmd}
            for cmd in (
                "echo hooks/shared/guard_fullpage.py",
                'python3 "/other/repo/hooks/shared/guard_fullpage.py"',
                f'wrapper python3 "{script}"',
                f'python3 "{script}" --custom',
                f'python3 "{script}" && echo user',
                'python3 "incomplete',
            )
        ]
        groups[1]["hooks"].extend(user_hooks)
        groups.append({"matcher": "other", "hooks": [groups[1]["hooks"][0]]})
        groups.append({"matcher": "empty", "hooks": []})
        data["hooks"]["CustomEvent"] = []
        config.write_text(json.dumps(data))

        result = imgskim_setup.init_agent_hooks("codex")
        self.assertFalse(result[0]["changed"])
        self.assertEqual(json.loads(config.read_text()), data)
        removed = imgskim_setup.uninstall_agent_hooks("codex")
        self.assertEqual(removed[0]["removed"], 2)
        remaining = json.loads(config.read_text())["hooks"]
        self.assertEqual(remaining["PreToolUse"][0]["hooks"], user_hooks)
        self.assertEqual(remaining["PreToolUse"][1:], groups[2:])
        self.assertEqual(remaining["CustomEvent"], [])

    @contextmanager
    def windows_setup(self, root, launcher="py.exe"):
        render = imgskim_setup._render_example

        def render_windows(example, _root):
            with patch.object(imgskim_setup, "os") as win, patch.object(shutil, "which", return_value=launcher):
                win.path = ntpath
                return render(example, root)

        def readable(script):
            # 模拟 Windows 仓库路径，实际检查本机脚本，配置只读写临时主目录。
            return script.is_relative_to(root) and ROOT.joinpath(*script.relative_to(root).parts).is_file()

        with (
            patch.object(imgskim_setup, "_render_example", render_windows),
            patch.object(imgskim_setup, "_script_readable", readable),
        ):
            yield

    def test_windows_templates_and_upgrade_in_isolated_home(self):
        root = PureWindowsPath(r"C:\My Tools\图片 & notes\imgskim")
        home = self.root / "windows-home"
        for agent, spec in imgskim_setup.AGENT_SPECS.items():
            with self.subTest(agent=agent), self.windows_setup(root):
                config = home / spec["rel_config"]
                config.parent.mkdir(parents=True)
                template = json.loads((ROOT / spec["example"]).read_text(encoding="utf-8"))
                scripts = []
                for groups in template[spec["root_key"]].values():
                    for group in groups:
                        hook = group["hooks"][0]
                        relative = shlex.split(hook["command"])[1].split("/path/to/imgskim/")[1]
                        script = root / relative
                        scripts.append(script)
                        hook.pop("commandWindows", None)
                        hook["command"] = shlex.join(["python3", str(script)])
                config.write_text(json.dumps(template), encoding="utf-8")

                before = config.read_bytes()
                preview = imgskim_setup.init_agent_hooks(agent, home_dir=home, dry_run=True)[0]
                self.assertTrue(preview["changed"])
                self.assertEqual(preview["update"], [script.name for script in scripts])
                self.assertFalse(preview["keep"])
                self.assertFalse(list(config.parent.glob("*.bak.*")))
                self.assertEqual(imgskim_setup.diagnose_agent_hooks(agent, home_dir=home)[agent]["status"], "legacy")
                self.assertEqual(config.read_bytes(), before)
                result = imgskim_setup.init_agent_hooks(agent, home_dir=home)[0]
                self.assertEqual(Path(result["backup"]).read_bytes(), before)
                events = json.loads(config.read_text(encoding="utf-8"))[spec["root_key"]]
                hooks = [hook for groups in events.values() for group in groups for hook in group["hooks"]]
                self.assertEqual(len(hooks), len(scripts))
                for hook, script in zip(hooks, scripts):
                    key = "commandWindows" if agent == "codex" else "command"
                    self.assertEqual(hook[key], f'py -3 "{script.as_posix()}"')
                    self.assertEqual(imgskim_setup._hook_script(hook), script)
                self.assertFalse(imgskim_setup.init_agent_hooks(agent, home_dir=home)[0]["changed"])
                self.assertEqual(
                    imgskim_setup.diagnose_agent_hooks(agent, home_dir=home)[agent]["status"], "configured"
                )
                removed = imgskim_setup.uninstall_agent_hooks(agent, home_dir=home)[0]
                self.assertEqual(removed["removed"], len(scripts))
                self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {})

    def test_windows_hook_matching_preserves_custom_commands(self):
        root = PureWindowsPath(r"C:\My Apps\imgskim")
        script = root / "hooks/agy/image_guard.py"
        with patch.object(shutil, "which", return_value=None):
            template = imgskim_setup._render_example(ROOT / "examples/agy-hooks.json", root)
        groups = template["imgskim-guard"]["PreToolUse"]
        self.assertEqual(groups[0]["hooks"][0]["command"], f'python "{script.as_posix()}"')
        managed = [
            {"type": "command", "command": f'python.exe "{script}"'},
            {"type": "command", "command": rf'"C:\Python 3\python.exe" "{script}"'},
            {"type": "command", "command": "py", "args": ["-3", str(script)]},
            {"type": "command", "command": f'python "{script}"', "command_windows": f'py -3 "{script}"'},
        ]
        custom = [
            {"type": "command", "command": f'wrapper python "{script}"'},
            {"type": "command", "command": f'py -3 "{script}" --custom'},
            {"type": "command", "command": "python", "args": [str(script), "--custom"]},
            {"type": "command", "command": f'python "{script}"', "commandWindows": "echo user"},
            {"type": "command", "command": f'python "{script}"', "args": ["--custom"]},
        ]
        config = Path.home() / imgskim_setup.AGENT_SPECS["agy"]["rel_config"]
        config.parent.mkdir(parents=True)
        groups[0]["hooks"] = managed + custom
        config.write_text(json.dumps(template))
        with self.windows_setup(root, launcher=None):
            result = imgskim_setup.uninstall_agent_hooks("agy")[0]
            self.assertEqual(result["removed"], len(managed))
            kept = json.loads(config.read_text())["imgskim-guard"]["PreToolUse"]
            self.assertEqual(kept[0]["hooks"], custom)
            self.assertFalse(imgskim_setup.init_agent_hooks("agy")[0]["changed"])

    def test_windows_claude_passes_shell_expressions_as_literal_paths(self):
        root = PureWindowsPath("C:/My $HOME/`docs`/imgskim")
        script = root / "hooks/claude/shrink_read_image.py"
        previous = {"type": "command", "command": shlex.join(["python3", str(script)]), "timeout": 42}
        config = Path.home() / ".claude/settings.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"hooks": {"PostToolUse": [{"matcher": "Read", "hooks": [previous]}]}}))
        with self.windows_setup(root):
            result = imgskim_setup.init_agent_hooks("claude")[0]
            self.assertEqual(result["update"], [script.name])
            merged = json.loads(config.read_text())["hooks"]["PostToolUse"]
            self.assertEqual(
                merged[0]["hooks"],
                [{"type": "command", "command": "py", "args": ["-3", script.as_posix()], "timeout": 42}],
            )
            self.assertFalse(imgskim_setup.init_agent_hooks("claude")[0]["changed"])
            self.assertEqual(imgskim_setup.uninstall_agent_hooks("claude")[0]["removed"], 2)
            self.assertEqual(json.loads(config.read_text()), {"hooks": {"PostToolUse": [merged[0]]}})

    def test_non_posix_cache_degradation(self):
        with patch.object(imgskim_common, "_is_posix", return_value=False):
            cache = imgskim_common.private_cache()
            self.assertTrue(cache.is_dir())

    # --- Group 8: Doctor, numeric range validation, redacted debug ---
    def test_doctor_rejects_unsafe_cache_and_distinguishes_absence(self):
        cache = imgskim_common.cache_dir_path()
        self.assertFalse(imgskim_common.cache_status()["exists"])
        self.assertFalse(imgskim_common.cache_status().get("unsafe"))
        cache.parent.mkdir()
        for kind in ("file", "link", "dangling"):
            with self.subTest(kind=kind):
                if kind == "file":
                    cache.write_text("occupied")
                else:
                    cache.symlink_to(self.cwd if kind == "link" else self.root / "missing", target_is_directory=True)
                report = imgskim_core.run_doctor()
                self.assertTrue(report["cache"]["exists"])
                self.assertTrue(report["cache"]["unsafe"])
                self.assertFalse(report["ok"])
                cache.unlink()

    def test_doctor_checks_ffmpeg_webp_output(self):
        ffmpeg = self.cwd / "ffmpeg"
        ffmpeg.write_bytes(b"no webp")
        with (
            patch.object(imgskim_core, "find_cwebp", return_value=None),
            patch.object(imgskim_core, "find_sips", return_value=None),
            patch.object(imgskim_core, "find_ffmpeg", return_value=str(ffmpeg)),
        ):
            with patch.object(subprocess, "check_output", return_value=b"") as probe:
                report = imgskim_core.run_doctor()
                self.assertFalse(report["encoders"]["ffmpeg"]["available"])
                self.assertFalse(report["ok"])
                self.assertIn("webp", probe.call_args.args[0])
                ffmpeg.write_bytes(b"with webp")
                probe.return_value = b"RIFF\x08\x00\x00\x00WEBPVP8 "
                self.assertTrue(imgskim_core.run_doctor()["ok"])
                ffmpeg.write_bytes(b"timeout")
                probe.side_effect = subprocess.TimeoutExpired("ffmpeg", 3)
                self.assertFalse(imgskim_core.run_doctor()["ok"])
                probe.side_effect = None
                self.assertTrue(imgskim_core.run_doctor()["ok"])

    def test_doctor_reports_missing_hooks_in_json_and_text(self):
        repo = self.root / "incomplete"
        for directory in ("bin", "lib"):
            shutil.copytree(ROOT / directory, repo / directory)
        report = imgskim_core.run_doctor(repo)
        self.assertFalse(report["ok"])
        missing = "hooks/codex/shrink_view_image.py"
        self.assertFalse(report["hooks"][missing]["exists"])
        proc = invoke_script(repo / "bin/imgskim", "--doctor", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(missing, proc.stdout)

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

    def trace_cwebp(self):
        """记录真实编码参数，按需补齐输出字节以精确测试收益边界。"""
        encoder = self.root / "cwebp"
        log = self.root / "calls.jsonl"
        encoder.write_text(
            f"#!{sys.executable}\n"
            "import json, os, subprocess, sys\n"
            f"with open({str(log)!r}, 'a') as calls:\n"
            "    print(json.dumps(sys.argv[1:]), file=calls)\n"
            f"subprocess.run([{imgskim_core.find_cwebp()!r}, *sys.argv[1:]], check=True)\n"
            "if 'TEST_BYTES' in os.environ:\n"
            "    with open(sys.argv[sys.argv.index('-o') + 1], 'ab') as output:\n"
            "        output.truncate(int(os.environ['TEST_BYTES']))\n"
        )
        encoder.chmod(0o700)
        os.environ["PATH"] = f"{self.root}{os.pathsep}{os.environ['PATH']}"

        def read_calls():
            return [json.loads(line) for line in log.read_text().splitlines()]

        return read_calls

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_cli_requires_at_least_five_percent_savings_with_or_without_resize(self):
        self.trace_cwebp()
        raw = make_png(1600, 100, compression=9).ljust(1000, b"\0")
        self.local_png.write_bytes(raw)
        for options in ([], ["--no-resize"]):
            for size, accepted in [(949, True), (950, True), (951, False), (1000, False), (1001, False)]:
                with self.subTest(options=options, size=size):
                    out = self.root / f"out-{len(options)}-{size}"
                    result = json.loads(
                        invoke_script(
                            CLI, self.local_png, *options, "--output-dir", out, "--json", TEST_BYTES=str(size)
                        ).stdout
                    )
                    self.assertEqual(result["changed"], accepted)
                    if accepted:
                        self.assertEqual(Path(result["path"]).stat().st_size, size)
                    else:
                        self.assertEqual(result["reason"], "no_gain")
                        self.assertEqual(result["path"], str(self.local_png))
                        self.assertEqual(result["new_dims"], [1600, 100])
                        self.assertEqual(result["new_bytes"], 1000)
                        self.assertEqual(list(out.iterdir()), [])
        self.assertEqual(self.local_png.read_bytes(), raw)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_batch_only_publishes_and_counts_qualified_exports(self):
        self.trace_cwebp()
        small = self.cwd / "small.png"
        small.write_bytes(make_png(1600, 100, compression=9))
        out = self.root / "out"
        out.mkdir()
        existing = out / "small.webp"
        existing.write_bytes(b"existing")
        os.environ.update(IMGSKIM_STATS="1", TEST_BYTES="1000")
        batch = json.loads(invoke_script(CLI, self.cwd, "--output-dir", out, "--json").stdout)
        changed, skipped = batch["results"]
        self.assertTrue(changed["changed"])
        self.assertFalse(skipped["changed"])
        self.assertEqual((skipped["path"], skipped["reason"]), (str(small), "no_gain"))
        self.assertEqual(existing.read_bytes(), b"existing")
        self.assertEqual(set(out.iterdir()), {existing, Path(changed["path"])})
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (2, 1))
        self.assertEqual(stats["by_encoder"], {"cwebp": 1})
        self.assertEqual(stats["saved_bytes"], len(self.png_bytes) - 1000)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_cli_replaces_oversized_legacy_cache_and_reuses_qualified_copy(self):
        first = json.loads(invoke_script(CLI, self.local_png, "--json").stdout)
        cached = Path(first["path"])
        good = cached.read_bytes()
        cached.write_bytes(good.ljust(len(self.png_bytes) + 1, b"\0"))
        os.environ["IMGSKIM_STATS"] = "1"
        refreshed = json.loads(invoke_script(CLI, self.local_png, "--json").stdout)
        self.assertEqual(refreshed, first)
        self.assertEqual(cached.read_bytes(), good)
        os.utime(cached, (123456, 123456))
        self.assertEqual(json.loads(invoke_script(CLI, self.local_png, "--json").stdout), refreshed)
        self.assertEqual(cached.stat().st_mtime, 123456)
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (2, 2))
        self.assertEqual(stats["by_encoder"], {"cwebp": 2})
        self.assertEqual(stats["saved_bytes"], 2 * (len(self.png_bytes) - len(good)))

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_batch_preserves_oversized_cache_used_as_an_input(self):
        first = json.loads(invoke_script(CLI, self.local_png, "--json").stdout)
        cached = Path(first["path"])
        oversized = cached.read_bytes().ljust(len(self.png_bytes) + 1, b"\0")
        cached.write_bytes(oversized)
        alias = self.cwd / "alias.webp"
        alias.symlink_to(cached)
        linked = self.cwd / "linked.webp"
        os.link(cached, linked)
        for source in (cached, alias, linked):
            with self.subTest(source=source):
                batch = json.loads(invoke_script(CLI, self.local_png, source, "--json").stdout)
                fresh, second = batch["results"]
                self.assertEqual(cached.read_bytes(), oversized)
                self.assertEqual(second["orig_bytes"], len(oversized))
                self.assertTrue(fresh["changed"])
                self.assertNotEqual(fresh["path"], str(cached))
                self.assertEqual(fresh["new_bytes"], first["new_bytes"])

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_batch_refresh_with_symlink_loop_uses_an_unused_cache_name(self):
        first = json.loads(invoke_script(CLI, self.local_png, "--json").stdout)
        cached = Path(first["path"])
        oversized = cached.read_bytes().ljust(len(self.png_bytes) + 1, b"\0")
        cached.write_bytes(oversized)
        os.utime(cached, (123456, 123456))
        loop = self.cwd / "loop.png"
        loop.symlink_to(loop.name)
        for cleanup in ("0", "1"):
            with self.subTest(cleanup=cleanup):
                proc = invoke_script(CLI, self.local_png, loop, "--json", IMGSKIM_CACHE_CLEANUP=cleanup)
                fresh, invalid = json.loads(proc.stdout)["results"]
                self.assertEqual(invalid["reason"], "missing")
                self.assertTrue(fresh["changed"], fresh)
                self.assertEqual(fresh["new_bytes"], first["new_bytes"])
                self.assertNotEqual(fresh["path"], str(cached))
                self.assertEqual(cached.read_bytes(), oversized)
                self.assertEqual(len(list(cached.parent.glob("skim-*"))), 2)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_batch_builds_input_ids_only_once_when_needed(self):
        inputs = [self.cwd / f"screen-{i}.png" for i in range(3)]
        for item in inputs:
            item.write_bytes(self.png_bytes)
        with patch.object(imgskim_common, "_input_file_ids", wraps=imgskim_common._input_file_ids) as collect:
            first = imgskim_core.batch_slim_images(inputs)
            self.assertEqual(imgskim_core.batch_slim_images(inputs), first)
            collect.assert_not_called()
            for cleanup in ("0", "1"):
                with self.subTest(cleanup=cleanup), patch.dict(os.environ, IMGSKIM_CACHE_CLEANUP=cleanup):
                    for result in first:
                        cached = Path(result["path"])
                        cached.write_bytes(cached.read_bytes().ljust(len(self.png_bytes) + 1, b"\0"))
                    collect.reset_mock()
                    self.assertEqual(imgskim_core.batch_slim_images(inputs), first)
                    collect.assert_called_once()

    def test_hooks_reject_external_copy_with_less_than_five_percent_savings(self):
        # 模拟旧 CLI 按缩放结果改写，并故意让元数据与实际文件大小不同。
        raw = make_png(1600, 100, compression=9).ljust(1000, b"\0")
        self.local_png.write_bytes(raw)
        copy = self.root / "copy.png"
        copy.write_bytes(make_png(1280, 80, compression=9).ljust(951, b"\0"))
        external = self.root / "imgskim"
        result = {
            "changed": True,
            "path": str(copy),
            "mime": "image/png",
            "orig_dims": [1600, 100],
            "new_dims": [1280, 80],
            "orig_bytes": 1000,
            "new_bytes": 800,
            "encoder": "external",
        }
        external.write_text(f"#!{sys.executable}\nprint({json.dumps(result)!r})\n")
        external.chmod(0o700)
        os.environ.update(IMGSKIM_BIN=str(external), IMGSKIM_MCP_MIN_B64="0", IMGSKIM_STATS="1")
        codex = {"cwd": str(self.cwd), "tool_input": {"path": self.local_png.name}}
        read = {
            "tool_input": {"file_path": self.local_png.name},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": b64(raw)}},
        }
        mcp = {"tool_response": [{"type": "image", "mimeType": "image/png", "data": b64(raw)}]}
        for script, payload in [(CODEX, codex), (READ, read), (MCP, mcp)]:
            with self.subTest(script=script):
                self.assertFalse(invoke_script(script, payload=payload).stdout)
        offload = invoke_script(MCP, payload=mcp, IMGSKIM_MCP_MODE="offload")
        saved = next(imgskim_common.cache_dir_path().glob("mcp-*.png"))
        self.assertIn(str(saved), offload.stdout)
        self.assertEqual(saved.read_bytes(), raw)
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"], stats["saved_bytes"]), (4, 0, 0))
        self.assertEqual(stats["by_encoder"], {})

    def test_external_copy_without_decoder_keeps_original_and_reports_why(self):
        copy = self.root / "copy.png"
        copy.write_bytes(make_png(1280, 144, compression=9))
        result = {"changed": True, "path": str(copy), "mime": "image/png"}
        os.environ.update(IMGSKIM_BIN="external", IMGSKIM_DEBUG="1", IMGSKIM_STATS="1")
        with (
            patch.object(imgskim_core, "find_executable", return_value=None),
            patch("subprocess.check_output", return_value=json.dumps(result)),
            patch("sys.stderr", new_callable=io.StringIO) as log,
        ):
            self.assertIsNone(imgskim_hook.run_imgskim(str(self.local_png)))
            self.assertIn("decoder_unavailable", log.getvalue())
            self.assertNotIn(str(self.root), log.getvalue())
            self.assertTrue(any("IMGSKIM_BIN" in warning for warning in imgskim_core.run_doctor()["warnings"]))
        self.assertEqual(imgskim_common.read_stats()["saved_bytes"], 0)

    def test_external_stats_exclude_rejected_read_and_private_encoder_path(self):
        copy = self.root / "copy.png"
        copy.write_bytes(make_png(1280, 144, compression=9))
        external = self.root / "imgskim"
        result = {"changed": True, "path": str(copy), "mime": "image/png", "encoder": str(external)}
        external.write_text(f"#!{sys.executable}\nprint({json.dumps(result)!r})\n")
        external.chmod(0o700)
        os.environ.update(IMGSKIM_BIN=str(external), IMGSKIM_STATS="1")
        read = {
            "tool_input": {"file_path": self.local_png.name},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": b64(self.png_bytes)}},
        }
        # Read 需要尺寸才能改写响应，Codex 只需要合格副本的路径。
        self.assertFalse(invoke_script(READ, payload=read).stdout)
        codex = {"cwd": str(self.cwd), "tool_input": {"path": self.local_png.name}}
        proc = invoke_script(CODEX, payload=codex, IMGSKIM_DEBUG="1")
        stats = imgskim_common.read_stats()
        if not (HAS_WEBP or imgskim_core.find_sips() or imgskim_core.find_ffmpeg()):
            self.assertFalse(proc.stdout)
            self.assertIn("decoder_unavailable", proc.stderr)
            self.assertEqual((stats["changed_runs"], stats["saved_bytes"]), (0, 0))
            return
        self.assertIn(str(copy), proc.stdout)
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (2, 1))
        self.assertEqual(stats["by_encoder"], {"external": 1})
        self.assertEqual(stats["saved_bytes"], len(self.png_bytes) - copy.stat().st_size)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_mcp_counts_savings_only_after_successful_offload(self):
        os.environ.update(IMGSKIM_STATS="1", IMGSKIM_STATS_DIR=str(self.root / "stats"), IMGSKIM_MCP_MODE="offload")
        block = {"type": "image", "data": b64(self.png_bytes), "mimeType": "image/png"}
        payload = {"tool_response": [block]}
        failed = invoke_script(MCP, payload=payload, IMGSKIM_CACHE_DIR=str(self.local_png))
        self.assertIn("落盘失败", failed.stdout)
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"], stats["saved_bytes"]), (1, 0, 0))
        self.assertEqual(stats["by_encoder"], {})
        success = invoke_script(MCP, payload=payload)
        saved = next(imgskim_common.cache_dir_path().glob("mcp-*.webp"))
        self.assertIn(str(saved), success.stdout)
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (2, 1))
        self.assertEqual(stats["saved_bytes"], len(self.png_bytes) - saved.stat().st_size)
        self.assertEqual(stats["by_encoder"], {"cwebp": 1})

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_detail_chart_retries_original_once_and_reuses_lossless_copy(self):
        read_calls = self.trace_cwebp()
        chart = self.cwd / "grid.png"
        raw = chart_png()
        chart.write_bytes(raw)
        result = json.loads(invoke_script(CLI, chart, "--json", IMGSKIM_STATS="1").stdout)
        self.assertTrue(result["changed"], result)
        saved = Path(result["path"])
        self.assertEqual(imgskim_core.read_dims_fast(saved), (2048, 1152))
        self.assertEqual(saved.read_bytes()[12:16], b"VP8L")
        self.assertLess(saved.stat().st_size, len(raw) * 0.9)
        self.assertEqual(chart.read_bytes(), raw)
        self.assertEqual(list(saved.parent.glob("skim-*")), [saved])
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (1, 1))
        self.assertEqual(stats["by_encoder"], {"cwebp": 1})
        self.assertEqual(stats["saved_bytes"], len(raw) - saved.stat().st_size)
        payload = {"cwd": str(self.cwd), "tool_input": {"path": chart.name}}
        codex = json.loads(invoke_script(CODEX, payload=payload).stdout)
        self.assertEqual(codex["hookSpecificOutput"]["updatedInput"]["path"], str(saved))
        first, retry = read_calls()
        self.assertEqual(first[first.index("-q") + 1], "85")
        self.assertEqual(retry[retry.index("-z") + 1], "7")
        for args in (first, retry):
            self.assertIn(str(chart), args)
            self.assertIn("2048", args)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_code_and_normal_images_stop_after_first_qualified_encode(self):
        read_calls = self.trace_cwebp()
        code = self.cwd / "review-code.png"
        code.write_bytes(code_png())
        batch = json.loads(invoke_script(CLI, code, self.local_png, "--json").stdout)
        calls = read_calls()
        self.assertEqual(len(calls), 2)
        for result, args, quality, dims in zip(batch["results"], calls, ("85", "78"), ([2048, 1152], [1280, 144])):
            self.assertTrue(result["changed"])
            self.assertEqual(result["new_dims"], dims)
            self.assertLessEqual(result["new_bytes"], result["orig_bytes"] * 0.95)
            self.assertEqual(args[args.index("-q") + 1], quality)
            self.assertNotIn("-z", args)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_chart_retry_respects_overrides_and_keeps_computer_coordinates(self):
        read_calls = self.trace_cwebp()
        raw = chart_png()
        chart = self.cwd / "grid.png"
        chart.write_bytes(raw)
        resized = json.loads(invoke_script(CLI, chart, "--max-edge", 1920, "--quality", 94, "--json").stdout)
        self.assertEqual(resized["new_dims"], [1920, 1080])
        self.assertEqual(Path(resized["path"]).read_bytes()[12:16], b"VP8L")
        first, retry = read_calls()
        self.assertEqual(first[first.index("-q") + 1], "94")
        self.assertIn("1920", retry)
        original = json.loads(invoke_script(CLI, chart, "--no-resize", "--json").stdout)
        self.assertTrue(original["changed"])
        self.assertEqual(original["new_dims"], [2560, 1440])

        os.environ.update(IMGSKIM_STATS="1", IMGSKIM_MCP_MIN_B64="0")
        read = {
            "tool_input": {"file_path": "grid.png"},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": b64(raw)}},
        }
        mcp = {
            "tool_name": "mcp__computer__screenshot",
            "tool_response": [{"type": "image", "mimeType": "image/png", "data": b64(raw)}],
        }
        file = json.loads(invoke_script(READ, payload=read).stdout)["hookSpecificOutput"]["updatedToolOutput"]["file"]
        self.assertEqual(file["dimensions"]["displayWidth"], 2048)
        detail = base64.b64decode(file["base64"])
        self.assertEqual(detail[12:16], b"VP8L")
        block = json.loads(invoke_script(MCP, payload=mcp).stdout)["hookSpecificOutput"]["updatedToolOutput"][0]
        full = base64.b64decode(block["data"])
        self.assertEqual(full, Path(original["path"]).read_bytes())
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (2, 2))
        self.assertEqual(stats["by_encoder"], {"cwebp": 2})
        self.assertEqual(stats["saved_bytes"], 2 * len(raw) - len(detail) - len(full))

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_inline_hooks_transcode_without_a_usable_persistent_cache(self):
        # 用普通文件占用缓存父目录，即使用特权用户运行也无法在其中建目录。
        self.cache_dir.write_bytes(b"occupied")
        os.environ.update(IMGSKIM_STATS="1", IMGSKIM_STATS_DIR=str(self.root / "stats"))
        read_calls = self.trace_cwebp()
        raw = b64(self.png_bytes)
        read = {
            "tool_input": {"file_path": str(self.local_png)},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": raw}},
        }
        mcp = {"tool_response": [{"type": "image", "mimeType": "image/png", "data": raw}]}
        for hook, payload in ((READ, read), (MCP, mcp)):
            with self.subTest(hook=hook.name):
                output = invoke_script(hook, payload=payload).stdout
                self.assertTrue(output)
                updated = json.loads(output)["hookSpecificOutput"]["updatedToolOutput"]
                data = updated["file"]["base64"] if hook == READ else updated[0]["data"]
                self.assertLess(len(base64.b64decode(data)), len(self.png_bytes) * 0.95)
        self.assertEqual(len(read_calls()), 2)
        self.assertEqual(self.cache_dir.read_bytes(), b"occupied")
        self.assertFalse(list(self.root.glob("imgskim-*")))
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (2, 2))

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_inline_cache_publish_failure_keeps_encoded_bytes_without_retry(self):
        read_calls = self.trace_cwebp()
        with patch.object(imgskim_core.os, "replace", side_effect=PermissionError):
            data, info = imgskim_hook.shrink_bytes(self.png_bytes, "image/png")
        self.assertEqual(len(read_calls()), 1)
        self.assertEqual(len(data), info["new_bytes"])
        self.assertFalse(Path(info["path"]).exists())
        self.assertFalse(list(self.cache_dir.rglob("skim-*")))

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_computer_reencodes_resized_cache_and_reuses_repaired_copy(self):
        read_calls = self.trace_cwebp()
        payload = {
            "tool_name": "mcp__computer__screenshot",
            "tool_response": [{"type": "image", "mimeType": "image/png", "data": b64(self.png_bytes)}],
        }
        original = invoke_script(MCP, payload=payload).stdout
        (cached,) = imgskim_common.cache_dir_path().glob("skim-*.webp")
        self.assertEqual(imgskim_core.read_dims_fast(cached), (1600, 180))
        resized = imgskim_core.slim_image(str(self.local_png), max_edge=1280)
        self.assertEqual(resized["new_dims"], (1280, 144))
        cached.write_bytes(Path(resized["path"]).read_bytes())
        self.assertEqual(invoke_script(MCP, payload=payload).stdout, original)
        self.assertEqual(imgskim_core.read_dims_fast(cached), (1600, 180))
        self.assertEqual(invoke_script(MCP, payload=payload).stdout, original)
        self.assertEqual(len(read_calls()), 3)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_inline_cache_reuses_qualified_bytes_and_distinguishes_changed_content(self):
        read_calls = self.trace_cwebp()
        raw = make_png(1600, 2, compression=9)
        read = {
            "cwd": str(self.cwd),
            "tool_input": {"file_path": "absent.png"},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": b64(raw)}},
        }
        mcp = {"tool_response": [{"type": "image", "mimeType": "image/png", "data": b64(raw)}]}
        os.environ.update(IMGSKIM_STATS="1", IMGSKIM_MCP_MIN_B64="0")
        first = invoke_script(READ, payload=read).stdout
        self.assertTrue(first)
        self.assertEqual(invoke_script(READ, payload=read).stdout, first)
        self.assertTrue(invoke_script(MCP, payload=mcp).stdout)
        self.assertEqual(len(read_calls()), 2)
        self.assertEqual(imgskim_common.read_stats()["changed_runs"], 3)
        self.assertFalse(list(self.cache_dir.rglob("*.png")))

        # 路径和尺寸相同，授权响应的像素已改变。
        changed = make_png(1600, 2, compression=9, rows=[b"\xf0\x80\x10" * 1600] * 2)
        self.assertEqual(len(raw), len(changed))
        read["tool_response"]["file"]["base64"] = b64(changed)
        self.assertNotEqual(invoke_script(READ, payload=read).stdout, first)
        self.assertEqual(len(read_calls()), 4)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_read_cache_cleanup_preserves_authorized_source(self):
        source = imgskim_common.private_cache() / f"mcp-{'a' * 32}.png"
        source.write_bytes(self.png_bytes)
        os.utime(source, (123456, 123456))
        payload = {
            "tool_input": {"file_path": str(source)},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": b64(self.png_bytes)}},
        }
        self.assertTrue(invoke_script(READ, payload=payload, IMGSKIM_CACHE_CLEANUP="1").stdout)
        self.assertTrue(source.exists())
        self.assertEqual(source.read_bytes(), self.png_bytes)

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_failed_or_out_of_budget_retry_never_publishes_first_attempt(self):
        self.local_png.write_bytes(make_png(1600, 2, compression=9))
        run = subprocess.run
        os.environ["IMGSKIM_STATS"] = "1"
        for elapsed, budgets in [(14, [15, 1]), (15, [15])]:
            with self.subTest(elapsed=elapsed), patch("time.monotonic", return_value=0) as clock:

                def run_encoder_command(cmd, elapsed=elapsed, **kwargs):
                    if "-z" in cmd:
                        raise subprocess.CalledProcessError(1, cmd)
                    result = run(cmd, **kwargs)
                    clock.return_value = elapsed
                    return result

                with patch("subprocess.run", side_effect=run_encoder_command) as commands:
                    result = imgskim_core.slim_image(str(self.local_png), deadline=15)
                self.assertEqual([c.kwargs["timeout"] for c in commands.call_args_list], budgets)
                self.assertFalse(result["changed"])
                self.assertEqual(result["path"], str(self.local_png))
                self.assertFalse(list(imgskim_common.cache_dir_path().glob("skim-*")))
        stats = imgskim_common.read_stats()
        self.assertEqual((stats["total_runs"], stats["changed_runs"]), (2, 0))
        self.assertEqual(stats["by_encoder"], {})

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_unprofitable_webp_does_not_retry_even_with_png_extension(self):
        seed = json.loads(invoke_script(CLI, self.local_png, "--json").stdout)
        self.local_png.write_bytes(Path(seed["path"]).read_bytes())
        read_calls = self.trace_cwebp()
        result = json.loads(invoke_script(CLI, self.local_png, "--min-bytes", "0", "--json", TEST_BYTES="1000").stdout)
        self.assertEqual(result["reason"], "no_gain")
        self.assertEqual(len(read_calls()), 1)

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
        nested = link_out / "nested"
        res_nested = json.loads(invoke_script(CLI, self.local_png, "--output-dir", nested, "--json").stdout)
        self.assertEqual(res_nested["reason"], "unsafe_output")
        self.assertFalse(nested.exists())

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_inline_stats_count_only_accepted_bytes_for_both_encoders(self):
        self.trace_cwebp()
        tiny = make_png(1600, 2, compression=9)
        for external in ("", str(CLI)):
            with self.subTest(external=external), patch.dict(os.environ, IMGSKIM_STATS="1", IMGSKIM_BIN=external):
                imgskim_common.reset_stats()
                # 这张小图现在可从无损回退获益，强制两个候选均超出原图体积。
                with patch.dict(os.environ, TEST_BYTES="1000"):
                    self.assertIsNone(imgskim_hook.shrink_bytes(tiny, "image/png"))
                stats = imgskim_common.read_stats()
                self.assertEqual(stats["total_runs"], 1)
                self.assertEqual(stats["changed_runs"], 0)
                self.assertEqual(stats["by_encoder"], {})
                data, _ = imgskim_hook.shrink_bytes(self.png_bytes, "image/png")
                stats = imgskim_common.read_stats()
                self.assertEqual(stats["total_runs"], 2)
                self.assertEqual(stats["changed_runs"], 1)
                self.assertEqual(stats["by_encoder"], {"cwebp": 1})
                self.assertEqual(stats["saved_bytes"], len(self.png_bytes) - len(data))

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

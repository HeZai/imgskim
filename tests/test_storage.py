"""本地统计与缓存的文件归属和并发行为。"""

import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from unittest.mock import patch

from test_contracts import CLI, CODEX, HAS_WEBP, MCP, READ, IsolatedCase, b64, imgskim_common, invoke_script


class StatsTests(IsolatedCase):
    def test_unsafe_explicit_root_cannot_read_or_reset_existing_stats(self):
        os.environ["IMGSKIM_STATS"] = "1"
        imgskim_common.record_stats({"changed": False})
        target = imgskim_common.stats_dir_path() / "stats.json"
        original = target.read_bytes()
        self.cache_dir.chmod(0o777)
        for op in ("--stats", "--reset-stats"):
            proc = invoke_script(CLI, op, "--json", check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(target.read_bytes(), original)

    def test_duplicate_stats_keys_conflict(self):
        os.environ["IMGSKIM_STATS"] = "1"
        imgskim_common.record_stats({"changed": False})
        target = imgskim_common.stats_dir_path() / "stats.json"
        before = '{"total_runs":"PRIVATE",' + target.read_text()[1:]
        target.write_text(before)
        self.assertIn("error", imgskim_common.read_stats())
        with self.assertRaises(PermissionError):
            imgskim_common.reset_stats()
        self.assertEqual(target.read_text(), before)

    def test_reset_absent_or_foreign_stats_does_not_create_a_lock(self):
        directory = imgskim_common.private_cache()
        self.assertFalse(imgskim_common.reset_stats())
        self.assertFalse(list(directory.iterdir()))
        target = directory / "stats.json"
        target.write_text('{"other": 1}')
        with self.assertRaises(PermissionError):
            imgskim_common.reset_stats()
        self.assertEqual(list(directory.iterdir()), [target])

    def test_unowned_stats_are_never_adopted_or_removed(self):
        for custom in (True, False):
            directory = self.root / "own" if custom else imgskim_common.cache_dir_path()
            directory.mkdir(mode=0o700, parents=True)
            target = directory / "stats.json"
            env = {"IMGSKIM_STATS_DIR": str(directory)} if custom else {}
            for foreign in ('{"total_runs":42}', '{"api_key":"SECRET"}', "[]", "{"):
                with self.subTest(custom=custom, foreign=foreign):
                    target.write_text(foreign)
                    invoke_script(CLI, self.cwd / "missing.png", IMGSKIM_STATS="1", **env)
                    self.assertEqual(target.read_text(), foreign)
                    for op in ("--stats", "--reset-stats"):
                        proc = invoke_script(CLI, op, "--json", check=False, **env)
                        self.assertNotEqual(proc.returncode, 0)
                        self.assertNotIn("SECRET", proc.stdout + proc.stderr)
                        self.assertEqual(target.read_text(), foreign)
            target.unlink()
            target.symlink_to(self.local_png)
            with patch.dict(os.environ, **env, IMGSKIM_STATS="1"), patch("sys.stderr"):
                imgskim_common.record_stats({"changed": False})
                self.assertNotEqual(invoke_script(CLI, "--reset-stats", check=False).returncode, 0)
            self.assertTrue(target.is_symlink())
            self.assertEqual(self.local_png.read_bytes(), self.png_bytes)

    def test_reset_waits_for_writer_then_new_processes_count_once(self):
        os.environ["IMGSKIM_STATS"] = "1"
        for _ in range(5):
            imgskim_common.record_stats({"changed": False})
        pending = threading.Event()
        resume = threading.Event()
        replace = os.replace

        def pause_replace(src, dst):
            pending.set()
            if not resume.wait(5):
                raise TimeoutError
            replace(src, dst)

        with ThreadPoolExecutor(max_workers=4) as pool:
            with patch("os.replace", side_effect=pause_replace):
                record = pool.submit(imgskim_common.record_stats, {"changed": False})
                self.assertTrue(pending.wait(3))
                reset = pool.submit(imgskim_common.reset_stats)
                try:
                    with self.assertRaises(FutureTimeout):
                        reset.result(timeout=0.1)
                finally:
                    resume.set()
                record.result()
                self.assertTrue(reset.result())
            self.assertEqual(imgskim_common.read_stats()["total_runs"], 0)
            list(pool.map(lambda i: invoke_script(CLI, self.cwd / f"{i}.png"), range(12)))
        self.assertEqual(imgskim_common.read_stats()["total_runs"], 12)

    def test_replace_failure_reclaims_private_temp_and_preserves_previous_stats(self):
        os.environ["IMGSKIM_STATS"] = "1"
        imgskim_common.record_stats({"changed": False})
        directory = imgskim_common.stats_dir_path()
        before = set(directory.iterdir())

        def fail(src, dst):
            self.assertEqual(os.stat(src).st_mode & 0o777, 0o600)
            raise PermissionError

        with patch("os.replace", side_effect=fail), patch("sys.stderr"):
            imgskim_common.record_stats({"changed": False})
        self.assertEqual(imgskim_common.read_stats()["total_runs"], 1)
        self.assertEqual(set(directory.iterdir()), before)


class CleanupTests(IsolatedCase):
    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_first_cache_user_gets_one_cleanup_even_after_skips(self):
        cache = imgskim_common.private_cache()
        for name, jobs in (("missing.png", "1"), ("skip.orig.png", "2"), ("invalid.png", "4")):
            first = self.cwd / name
            if name != "missing.png":
                first.write_bytes(self.png_bytes if "orig" in name else b"bad")
            expired = [cache / f"skim-{i:016x}.webp" for i in range(51)]
            for file in expired:
                file.write_bytes(b"expired")
                os.utime(file, (1, 1))
            invoke_script(CLI, first, self.local_png, self.local_png, "--jobs", jobs, IMGSKIM_CACHE_CLEANUP="1")
            self.assertEqual(sum(f.exists() for f in expired), 1)

    def test_explicit_clean_reports_delete_and_scan_failures(self):
        cache = imgskim_common.private_cache()
        item = cache / f"skim-{'a' * 16}.jpg"
        item.write_bytes(b"1")
        with patch("os.unlink", side_effect=PermissionError):
            info = imgskim_common.clean_cache_explicit(all_files=True)
        self.assertEqual((info["removed_files"], info["remaining_files"], info["failed_files"]), (0, 1, 1))
        with patch("os.unlink", side_effect=FileNotFoundError):
            info = imgskim_common.clean_cache_explicit(all_files=True)
        self.assertEqual((info["removed_files"], info["remaining_files"], info["failed_files"]), (0, 0, 0))
        with patch("os.scandir", side_effect=PermissionError):
            info = imgskim_common.clean_cache_explicit(all_files=True)
        self.assertTrue(info["errors"])
        self.assertIsNone(info["remaining_files"])
        cache.chmod(0o755)
        proc = invoke_script(CLI, "--cache-clean", "--all", "--json", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIsNone(json.loads(proc.stdout)["remaining_files"])
        self.assertTrue(item.exists())

    def test_cursor_cannot_truncate_a_link_or_leave_failed_temporary_files(self):
        cache = imgskim_common.private_cache()
        old_temp = cache / f".cleanup-cursor.{os.getpid()}.tmp"
        old_temp.symlink_to(self.local_png)
        with patch("os.replace", side_effect=PermissionError):
            result = imgskim_common.clean_cache_explicit(all_files=True)
        self.assertEqual(self.local_png.read_bytes(), self.png_bytes)
        self.assertEqual(list(cache.iterdir()), [old_temp])
        self.assertTrue(result["errors"])


class CacheLocationTests(IsolatedCase):
    def test_dangling_default_root_is_unusable_for_readers_and_writers(self):
        os.environ.pop("IMGSKIM_CACHE_DIR")
        os.environ.update(XDG_CACHE_HOME=str(self.cache_dir), IMGSKIM_STATS="1")
        self.cache_dir.symlink_to(self.root / "missing", target_is_directory=True)
        expected = self.root / f"imgskim-{os.getuid()}"
        self.assertEqual(imgskim_common.cache_status()["dir"], str(expected))
        self.assertFalse(expected.exists())
        cache = imgskim_common.private_cache()
        self.assertEqual(cache, expected)
        (cache / "skim-1234567890abcdef.webp").write_bytes(b"test")
        imgskim_common.record_stats({"changed": False})
        self.assertEqual(imgskim_common.read_stats()["total_runs"], 1)
        self.assertEqual(imgskim_common.cache_status()["managed_files"], 1)
        self.assertEqual(imgskim_common.clean_cache_explicit(all_files=True)["removed_files"], 1)
        self.assertTrue(self.cache_dir.is_symlink())

    @unittest.skipUnless(HAS_WEBP, "需要 cwebp")
    def test_unusable_default_uses_same_temporary_location_everywhere(self):
        os.environ.pop("IMGSKIM_CACHE_DIR")
        os.environ["XDG_CACHE_HOME"] = str(self.local_png)
        cache = self.root / f"imgskim-{os.getuid()}"
        for args in (("--cache-status",), ("--doctor",), ("--cache-clean", "--dry-run")):
            info = json.loads(invoke_script(CLI, *args, "--json").stdout)
            self.assertEqual(Path(info.get("cache", info)["dir"]), cache)
            self.assertFalse(cache.exists())
        original = json.loads(invoke_script(CLI, self.local_png, "--json").stdout)
        target = Path(original["path"])
        self.assertEqual(target.parent, cache)
        os.utime(target, (1, 1))
        codex = {"cwd": str(self.cwd), "tool_input": {"path": self.local_png.name}}
        self.assertIn(str(target), invoke_script(CODEX, payload=codex).stdout)
        self.assertEqual(target.stat().st_mtime, 1)
        raw = b64(self.png_bytes)
        read = {
            "tool_input": {"file_path": "screen.png"},
            "tool_response": {"type": "image", "file": {"type": "image/png", "base64": raw}},
        }
        self.assertTrue(invoke_script(READ, payload=read).stdout)
        mcp = {"tool_response": [{"type": "image", "mimeType": "image/png", "data": raw}]}
        self.assertIn(str(cache), invoke_script(MCP, payload=mcp, IMGSKIM_MCP_MODE="offload").stdout)
        self.assertEqual(json.loads(invoke_script(CLI, "--cache-status", "--json").stdout)["managed_files"], 3)
        self.assertEqual(json.loads(invoke_script(CLI, "--cache-clean", "--all", "--json").stdout)["removed_files"], 3)
        self.assertEqual(self.local_png.read_bytes(), self.png_bytes)

    def test_unsafe_managed_directory_is_never_bypassed(self):
        os.environ.pop("IMGSKIM_CACHE_DIR")
        os.environ["XDG_CACHE_HOME"] = str(self.cache_dir)
        target = imgskim_common.cache_dir_path()
        target.parent.mkdir()
        target.symlink_to(self.cwd, target_is_directory=True)
        self.assertTrue(imgskim_common.cache_status()["unsafe"])
        with self.assertRaises(PermissionError):
            imgskim_common.private_cache()
        self.assertFalse((self.root / target.name).exists())

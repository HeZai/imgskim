"""批量处理、路径边界与内联图复用回归。"""

import importlib.util
import io
import json
import os
import subprocess
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from test_contracts import (
    AGY,
    CLI,
    CODEX,
    HAS_WEBP,
    MCP,
    IsolatedCase,
    b64,
    imgskim_common,
    imgskim_core,
    imgskim_hook,
    invoke_script,
    make_png,
)


def load_hook(script):
    spec = importlib.util.spec_from_file_location(script.stem, script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HookBoundaryTests(IsolatedCase):
    def test_extended_drive_paths_are_local_but_device_and_unc_paths_are_not(self):
        for path in (r"\\?\C:\repo\screen.png", r"\\?\d:\repo", r"C:\repo", "D:/repo"):
            self.assertFalse(imgskim_common.is_remote_or_uri(path), path)
        for path in (r"\\?\UNC\localhost\share\a.png", r"\\.\UNC\localhost\share", r"\\?\C:relative", r"\\?\device"):
            self.assertTrue(imgskim_common.is_remote_or_uri(path), path)

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_native_hook_processes_accept_local_files_and_ignore_unc(self):
        for name in (
            str(self.local_png),
            self.local_png.as_posix(),
            r"\\localhost\share\screen.png",
            "//localhost/share/screen.png",
        ):
            with self.subTest(path=name):
                local = name in (str(self.local_png), self.local_png.as_posix())
                codex = {"cwd": str(self.cwd), "tool_input": {"path": name}}
                agy = {"cwd": str(self.cwd), "toolCall": {"args": {"AbsolutePath": name}}}
                response = invoke_script(CODEX, payload=codex).stdout
                decision = json.loads(invoke_script(AGY, payload=agy).stdout)
                self.assertEqual(decision["decision"], "allow")
                if local:
                    copy = json.loads(response)["hookSpecificOutput"]["updatedInput"]["path"]
                    self.assertTrue(Path(copy).is_file())
                    self.assertIn("overwrite", decision)
                else:
                    self.assertFalse(response)
                    self.assertNotIn("overwrite", decision)

    def test_remote_path_and_cwd_stop_before_filesystem_access(self):
        for script in (CODEX, AGY):
            hook = load_hook(script)
            for remote in (
                r"\\example.invalid\share\a.png",
                r"\/host\share\a.png",
                r"/\host\share\a.png",
                r"\\?\UNC\host\share\a.png",
                "//host/share/a.png",
                "file:///tmp/a.png",
            ):
                for cwd, name in ((str(self.cwd), remote), (remote, "screen.png")):
                    payload = {"cwd": cwd, "tool_input": {"path": name}, "toolCall": {"args": {"Path": name}}}
                    with (
                        self.subTest(script=script, cwd=cwd, path=name),
                        patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
                        redirect_stdout(io.StringIO()) as out,
                        patch("os.path.isdir", side_effect=AssertionError("不能读取远程目录")),
                        patch("os.path.realpath", side_effect=AssertionError("不能解析远程路径")),
                    ):
                        hook.main()
                        if script == AGY:
                            self.assertEqual(json.loads(out.getvalue()), {"decision": "allow"})
                        else:
                            self.assertFalse(out.getvalue())

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_explicit_image_alias_with_extensionless_target(self):
        blob = self.cwd / "blob"
        self.local_png.rename(blob)
        self.local_png.symlink_to(blob)
        payload = {"cwd": str(self.cwd), "tool_input": {"path": self.local_png.name}}
        result = json.loads(invoke_script(CLI, self.local_png, "--json").stdout)
        self.assertTrue(result["changed"])
        output = json.loads(invoke_script(CODEX, payload=payload).stdout)
        self.assertEqual(output["hookSpecificOutput"]["updatedInput"]["path"], result["path"])
        self.assertEqual(imgskim_core.slim_image(str(blob))["reason"], "not_image")
        blob.write_bytes(b"not an image")
        self.assertEqual(imgskim_core.slim_image(str(self.local_png))["reason"], "invalid_image")
        self.assertFalse(invoke_script(CODEX, payload=payload).stdout)
        outside = self.root / "other"
        outside.write_bytes(self.png_bytes)
        self.local_png.unlink()
        self.local_png.symlink_to(outside)
        self.assertFalse(invoke_script(CODEX, payload=payload).stdout)

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_external_cli_keeps_extension_and_checked_target_when_alias_changes(self):
        blob = self.cwd / "blob"
        self.local_png.rename(blob)
        self.local_png.symlink_to(blob)
        payload = {"cwd": str(self.cwd), "tool_input": {"path": self.local_png.name}}
        default = json.loads(invoke_script(CODEX, payload=payload).stdout)
        os.environ["IMGSKIM_BIN"] = str(CLI)
        self.assertEqual(json.loads(invoke_script(CODEX, payload=payload).stdout), default)
        self.assertEqual(json.loads(invoke_script(CLI, blob, "--json").stdout)["reason"], "not_image")

        # 在启动真实 CLI 的最后一刻改指链接，旧路径不能再参与读取。
        outside = self.root / "outside.png"
        outside.write_bytes(b"outside")
        check_output = subprocess.check_output
        hook = load_hook(CODEX)

        def redirect_alias(cmd, **options):
            self.assertIn(str(blob), cmd)
            self.assertNotIn(str(self.local_png), cmd)
            self.local_png.unlink()
            self.local_png.symlink_to(outside)
            return check_output(cmd, **options)

        with (
            patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
            redirect_stdout(io.StringIO()) as out,
            patch.object(subprocess, "check_output", side_effect=redirect_alias) as run,
        ):
            hook.main()
        run.assert_called_once()
        self.assertEqual(json.loads(out.getvalue()), default)
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_shrink_normalizes_whitespace_before_threshold(self):
        data = b64(self.png_bytes)
        block = {"type": "image", "mimeType": "image/png", "data": data[:76] + "\r\n" + data[76:] + "\n"}
        for extra in (0, 1):
            os.environ["IMGSKIM_MCP_MIN_B64"] = str(len(data) + extra)
            hook = load_hook(MCP)
            with patch.object(imgskim_hook, "shrink_bytes", return_value=None) as encode:
                self.assertEqual(hook.process_blocks([block], False, time.monotonic() + 10), [block])
                self.assertEqual(encode.call_count, 1 - extra)

    def test_reuse_keeps_each_envelope_and_counts_delivered_blocks(self):
        os.environ.update(IMGSKIM_STATS="1", IMGSKIM_MCP_MIN_B64="0")
        data = b64(self.png_bytes)
        native = {"type": "image", "data": data, "mimeType": "IMAGE/PNG", "_meta": {"n": 1}}
        other = {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": data + "\n", "extra": 1},
            "annotations": {"a": 2},
        }
        text = {"type": "text", "text": "说明"}
        blocks = [native, text, other, dict(native, data=b64(make_png(30, 20)))]
        info = {"mime": "image/webp", "changed": True, "orig_bytes": 100, "new_bytes": 12, "encoder": "cwebp"}
        for workers in (1, 4):
            os.environ["IMGSKIM_MCP_CONCURRENCY"] = str(workers)
            hook = load_hook(MCP)
            for response in ((b"result", info), None):
                imgskim_common.reset_stats()
                with patch.object(imgskim_hook, "shrink_bytes", return_value=response) as shrink:
                    output = hook.process_blocks(blocks, True, time.monotonic() + 10)
                    self.assertEqual(shrink.call_count, 2)
                    self.assertTrue(all(call.kwargs["no_resize"] for call in shrink.call_args_list))
                if response:
                    self.assertEqual(output[0], dict(native, data=b64(b"result"), mimeType="image/webp"))
                    self.assertEqual(output[1], text)
                    self.assertEqual(
                        output[2],
                        dict(other, source=dict(other["source"], media_type="image/webp", data=b64(b"result"))),
                    )
                    self.assertEqual(imgskim_common.read_stats()["saved_bytes"], 3 * 88)
                else:
                    self.assertEqual(output, blocks)
                self.assertEqual(imgskim_common.read_stats()["total_runs"], 3)

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_repeated_mcp_images_share_only_within_shrink(self):
        hook = load_hook(MCP)
        image = {"type": "image", "data": b64(self.png_bytes), "mimeType": "image/png"}
        for expected in (1, 0):
            with patch.object(imgskim_core, "encode", wraps=imgskim_core.encode) as encode:
                outputs = hook.process_blocks([image] * 4, False, time.monotonic() + 15)
                self.assertEqual(encode.call_count, expected)
                self.assertTrue(all(block["mimeType"] == "image/webp" for block in outputs))
        os.environ["IMGSKIM_MCP_MODE"] = "offload"
        offloaded = load_hook(MCP).process_blocks([image] * 2, False, time.monotonic() + 15)
        self.assertNotEqual(offloaded[0]["text"], offloaded[1]["text"])


class BatchTests(IsolatedCase):
    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_index_flush_rejects_replaced_or_unsafe_cache_directory(self):
        for kind in ("symlink", "replacement", "permissions"):
            if kind == "permissions" and os.name != "posix":
                continue
            with self.subTest(kind=kind), patch.dict(os.environ, IMGSKIM_CACHE_DIR=str(self.root / kind)):
                self._check_replaced_cache(kind)

    def _check_replaced_cache(self, kind):
        original = imgskim_core.slim_image
        cache = imgskim_common.private_cache()
        previous = cache.with_name("previous")

        def swap_after_first(path, **kwargs):
            result = original(path, **kwargs)
            if not previous.exists():
                self.assertTrue(result["changed"])
                if kind == "permissions":
                    cache.chmod(0o755)
                    return result
                cache.rename(previous)
                if kind == "symlink":
                    target = cache.with_name("target")
                    target.mkdir(mode=0o700)
                    cache.symlink_to(target, target_is_directory=True)
                else:
                    cache.mkdir(mode=0o700)
            return result

        with patch.object(imgskim_core, "slim_image", side_effect=swap_after_first):
            inputs = [self.local_png, self.local_png] if kind == "symlink" else [self.local_png]
            results = imgskim_core.batch_slim_images(inputs)
        if kind == "symlink":
            self.assertEqual(results[1]["reason"], "unsafe_cache")
        self.assertFalse((cache / ".verified-v1").exists())

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_parallel_batch_looks_up_each_codec_once(self):
        files = []
        for i in range(16):
            image = self.cwd / f"frame{i}.png"
            image.write_bytes(make_png(120 + i, 80))
            files.append(image)
        find = imgskim_core.find_executable

        def slow_lookup(*args, **kwargs):
            # 查找期间让其他工作线程也进入同一批次的首次访问。
            time.sleep(0.02)
            return find(*args, **kwargs)

        with patch.object(imgskim_core, "find_executable", side_effect=slow_lookup) as lookup:
            results = imgskim_core.batch_slim_images(files, jobs=4)
        self.assertTrue(all(item["changed"] for item in results))
        names = [call.args[0] for call in lookup.call_args_list]
        self.assertIn("cwebp", names)
        self.assertIn("dwebp", names)
        self.assertEqual(len(names), len(set(names)), names)

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_index_and_stats_are_shared_without_stale_codec_or_image(self):
        os.environ["IMGSKIM_STATS"] = "1"
        inputs = []
        for i in range(8):
            p = self.cwd / f"test{i}.png"
            p.write_bytes(make_png(120 + i, 80))
            inputs.append(p)
        with patch.object(imgskim_common, "atomic_write", wraps=imgskim_common.atomic_write) as write:
            results = imgskim_core.batch_slim_images(inputs, jobs=4)
            self.assertTrue(all(x["changed"] for x in results))
            self.assertCountEqual([c.args[0].name for c in write.call_args_list], ["stats.json", ".verified-v1"])
        with (
            patch.object(imgskim_core, "find_executable", wraps=imgskim_core.find_executable) as find,
            patch.object(imgskim_common, "_verified_entries", wraps=imgskim_common._verified_entries) as read,
            patch.object(imgskim_core, "_decode_image", wraps=imgskim_core._decode_image) as decode,
        ):
            self.assertEqual(imgskim_core.batch_slim_images(inputs), results)
            decode.assert_not_called()
            self.assertEqual(read.call_count, 1)
            lookups = [c.args[0] for c in find.call_args_list]
            self.assertEqual(len(lookups), len(set(lookups)))
        self.assertEqual(imgskim_common.read_stats()["changed_runs"], 16)
        Path(results[0]["path"]).write_bytes(b"broken")
        with patch.object(imgskim_core, "find_executable", return_value=None):
            self.assertFalse(any(r["changed"] for r in imgskim_core.batch_slim_images(inputs)))
        self.assertEqual(imgskim_core.batch_slim_images(inputs), results)
        self.assertEqual(imgskim_common.read_stats()["total_runs"], 32)

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_verification_limit_does_not_evict_the_rest_of_the_batch(self):
        inputs = []
        for i in range(5):
            p = self.cwd / f"item{i}.png"
            p.write_bytes(make_png(120 + i, 80))
            inputs.append(p)
        with patch.object(imgskim_common, "_VERIFIED_LIMIT", 4):
            first = imgskim_core.batch_slim_images(inputs)
            with patch.object(imgskim_core, "_decode_image", wraps=imgskim_core._decode_image) as decode:
                self.assertEqual(imgskim_core.batch_slim_images(inputs), first)
                self.assertEqual(decode.call_count, 1)

    def test_scan_filters_suffix_before_file_checks(self):
        (self.cwd / "notes.txt").touch()
        (self.cwd / "alias.png").symlink_to(self.local_png)
        for recursive in (True, False):
            with patch.object(Path, "is_symlink", autospec=True, side_effect=Path.is_symlink) as links:
                self.assertEqual(
                    imgskim_core.collect_image_inputs([self.cwd], recursive=recursive), [str(self.local_png)]
                )
                self.assertFalse(any(c.args[0].suffix == ".txt" for c in links.call_args_list))

    def test_recursive_preview_prunes_only_the_output_tree(self):
        out = self.cwd / "album" / "out"
        peer = out.with_name("out-more") / "peer.png"
        other = self.root / "other" / "other.png"
        explicit = out / "nested" / "named.png"
        for path in (peer, other, explicit, out / "old.png", explicit.with_name("ignored.png")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.png_bytes)
        args = [self.cwd, other.parent, explicit, "-r", "--dry-run", "--output-dir", out / ".." / "out"]
        expected = list(map(str, [self.local_png, peer, other, explicit]))
        preview = json.loads(invoke_script(CLI, *args, "--json").stdout)
        self.assertEqual(preview["count"], len(expected))
        self.assertEqual([r["path"] for r in preview["results"]], expected)
        self.assertEqual(invoke_script(CLI, *args).stdout.splitlines(), expected)
        self.assertFalse(self.cache_dir.exists())

        # 递归时不进入输出子树，不能等扫描完才过滤结果。
        with patch("os.scandir", wraps=os.scandir) as scan:
            imgskim_core.collect_image_inputs([self.cwd], recursive=True, output_dir=out)
        self.assertNotIn(out, [Path(c.args[0]) for c in scan.call_args_list])

    def test_recursive_output_equal_to_any_input_fails_before_writing(self):
        other = self.root / "second"
        other.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(other, target_is_directory=True)
        for source, out in ((other, other), (other, self.cwd / ".." / "second"), (alias, other)):
            for flags in ([], ["--json"], ["--dry-run"], ["--dry-run", "--json"]):
                with self.subTest(source=source, out=out, flags=flags):
                    proc = invoke_script(CLI, self.cwd, source, "-r", "--output-dir", out, *flags, check=False)
                    self.assertEqual(proc.returncode, 2)
                    self.assertEqual(proc.stdout, "")
                    self.assertIn("--output-dir must differ", proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertEqual(list(other.iterdir()), [])
        self.assertFalse(self.cache_dir.exists())

    def test_recursive_preview_does_not_create_output_or_change_nonrecursive_scan(self):
        out = self.cwd / "new" / "out"
        for destination, options in ((out, ["-r"]), (self.cwd, [])):
            proc = invoke_script(CLI, self.cwd, *options, "--output-dir", destination, "--dry-run")
            self.assertEqual(proc.stdout.splitlines(), [str(self.local_png)])
        self.assertFalse(out.parent.exists())

    @skipUnless(HAS_WEBP, "需要 cwebp")
    def test_three_recursive_exports_keep_order_and_do_not_overwrite(self):
        second = self.cwd / "more" / self.local_png.name
        second.parent.mkdir()
        second.write_bytes(make_png(800, 120))
        out = self.cwd / "export"
        out.mkdir()
        existing = out / "screen.webp"
        existing.write_bytes(b"existing")
        alias = self.cwd / "alias.png"
        alias.symlink_to(self.local_png)
        args = [self.cwd, "--recursive", "--output-dir", out, "--json"]
        originals = {path: path.read_bytes() for path in (self.local_png, second, existing)}
        for run in range(3):
            preview = json.loads(invoke_script(CLI, *args, "--dry-run").stdout)
            self.assertEqual([r["path"] for r in preview["results"]], [str(self.local_png), str(second)])
            batch = json.loads(invoke_script(CLI, *args).stdout)
            self.assertEqual(batch["count"], 2)
            self.assertEqual([r["orig_dims"] for r in batch["results"]], [[1600, 180], [800, 120]])
            for result in batch["results"]:
                path = Path(result["path"])
                self.assertTrue(result["changed"])
                self.assertEqual(path.parent, out)
                self.assertRegex(path.name, r"^screen-[0-9a-f]{8}" + (f"-{run}" if run else "") + r"\.webp$")
                self.assertNotIn(path, originals)
                originals[path] = path.read_bytes()
            self.assertTrue(alias.is_symlink())
            for path, data in originals.items():
                self.assertEqual(path.read_bytes(), data)

    def test_cleanup_skips_processed_names_before_full_validation(self):
        cache = imgskim_common.private_cache()
        os.environ["IMGSKIM_CACHE_CLEANUP"] = "1"
        for i in range(7):
            (cache / f"skim-{i:016x}.jpg").touch()
        (cache / "skim-foreign.jpg").touch()
        with patch.object(
            imgskim_common, "_is_managed_cache_name", wraps=imgskim_common._is_managed_cache_name
        ) as check:
            for _ in range(3):
                imgskim_common.cleanup_cache(cache, max_scan=3)
            names = [c.args[0] for c in check.call_args_list if c.args[0].startswith("skim-")]
            self.assertEqual(len(names), 8)
            self.assertEqual(len(set(names)), 8)

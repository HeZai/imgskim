"""隔离安装、配置预检和客户端诊断。"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

from test_contracts import CLI, ROOT, IsolatedCase, imgskim_setup, invoke_script


def snapshot(root):
    return {
        p.relative_to(root): (
            p.lstat().st_mode,
            os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None,
        )
        for p in root.rglob("*")
    }


class InstallerTests(IsolatedCase):
    def test_install_arguments_and_previews_never_change_home_or_repo(self):
        repo = self.root / "repo copy"
        for part in ("bin", "lib", "hooks", "scripts", "examples"):
            shutil.copytree(ROOT / part, repo / part, ignore=shutil.ignore_patterns("__pycache__"))
        cli = repo / "bin/imgskim"
        install = repo / "scripts/install.sh"
        home = Path.home()
        link = home / ".local/bin/imgskim"
        os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
        for remove in (False, True):
            direction = ["--uninstall"] if remove else []
            if remove:
                subprocess.run([install, "--init", "all"], capture_output=True, check=True)
                self.assertTrue(link.is_symlink())
            cli.chmod(0o600)
            before = snapshot(self.root)
            for target in ([], [""], ["bogus"], ["--dry-run"], ["--uninstall"]):
                with self.subTest(remove=remove, invalid=target):
                    proc = subprocess.run([install, *direction, "--init", *target], capture_output=True)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertEqual(snapshot(self.root), before)
            op = "--uninstall" if remove else "--init"
            for target in ("codex", "claude", "agy", "all"):
                with self.subTest(remove=remove, target=target):
                    self.assertNotEqual(
                        invoke_script(
                            cli, op, target, "--home-dir", "", check=False, PYTHONDONTWRITEBYTECODE="1"
                        ).returncode,
                        0,
                    )
                    for args in (["--dry-run", "--init", target], ["--init", target, "--dry-run"]):
                        subprocess.run([install, *direction, *args], capture_output=True, check=True)
                    self.assertEqual(snapshot(self.root), before)
        subprocess.run([install, "--uninstall", "--init", "all"], capture_output=True, check=True)
        self.assertFalse(link.is_symlink())


class SetupTests(IsolatedCase):
    def config(self, agent):
        return Path.home() / imgskim_setup.AGENT_SPECS[agent]["rel_config"]

    def test_all_targets_preflight_before_first_change_in_both_directions(self):
        claude = self.config("claude")
        claude.parent.mkdir()
        for action in ("--init", "--uninstall"):
            if action == "--uninstall":
                imgskim_setup.init_agent_hooks("codex")
            for bad in ([], {"hooks": None}, {"hooks": {"PostToolUse": [{"hooks": "bad"}]}}):
                claude.write_text(json.dumps(bad))
                before = snapshot(Path.home())
                for options in ([], ["--dry-run"]):
                    proc = invoke_script(CLI, action, "all", *options, check=False)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn("claude", proc.stderr)
                    self.assertEqual(snapshot(Path.home()), before)
        claude.unlink()
        claude.parent.rmdir()
        claude.parent.symlink_to(self.cwd, target_is_directory=True)
        with self.assertRaises(OSError):
            imgskim_setup.uninstall_agent_hooks("all")
        self.assertTrue(json.loads(self.config("codex").read_text()))

    def test_keep_empty_groups_and_user_extensions_across_round_trip(self):
        for agent, spec in imgskim_setup.AGENT_SPECS.items():
            cfg = self.config(agent)
            cfg.parent.mkdir(parents=True)
            group = json.loads((ROOT / spec["example"]).read_text())[spec["root_key"]]["PreToolUse"][0]
            original = {spec["root_key"]: {"PreToolUse": [dict(group, hooks=[]), dict(group, hooks=[], custom=True)]}}
            cfg.write_text(json.dumps(original))
            self.assertTrue(imgskim_setup.init_agent_hooks(agent)[0]["changed"])
            self.assertFalse(imgskim_setup.init_agent_hooks(agent)[0]["changed"])
            self.assertTrue(imgskim_setup.uninstall_agent_hooks(agent)[0]["changed"])
            self.assertFalse(imgskim_setup.uninstall_agent_hooks(agent)[0]["changed"])
            self.assertEqual(json.loads(cfg.read_text()), original)

    def test_preserve_empty_sections_events_and_custom_script_options(self):
        cfg = self.config("codex")
        cfg.parent.mkdir()
        template = json.loads((ROOT / "examples/codex-hooks.json").read_text().replace("/path/to/imgskim", str(ROOT)))
        custom = template["hooks"]["PreToolUse"][0]
        custom["hooks"][0].update(timeout=99, statusMessage="MY CUSTOM TEXT")
        for original in ({"hooks": {}}, {"hooks": {"PreToolUse": []}}, {"hooks": {"PreToolUse": [custom]}}):
            with self.subTest(original=original):
                cfg.write_text(json.dumps(original))
                self.assertTrue(imgskim_setup.init_agent_hooks("codex")[0]["changed"])
                self.assertFalse(imgskim_setup.init_agent_hooks("codex")[0]["changed"])
                self.assertTrue(imgskim_setup.uninstall_agent_hooks("codex")[0]["changed"])
                self.assertEqual(json.loads(cfg.read_text()), original)

    def test_non_roundtrippable_json_is_rejected_before_setup(self):
        cfg = self.config("claude")
        cfg.parent.mkdir()
        for raw in ('{"hooks":{"SECRET":[]},"hooks":{}}', r'{"SECRET":"\ud800"}', '{"SECRET":NaN}'):
            with self.subTest(raw=raw):
                cfg.write_text(raw)
                before = snapshot(Path.home())
                for action in ("--init", "--uninstall", "--doctor"):
                    proc = invoke_script(CLI, action, "all", "--json", check=False)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertNotIn("SECRET", proc.stdout + proc.stderr)
                    self.assertNotIn("Traceback", proc.stderr)
                    self.assertEqual(snapshot(Path.home()), before)
                    if action == "--doctor":
                        self.assertEqual(json.loads(proc.stdout)["clients"]["claude"]["status"], "invalid")

    def test_doctor_rejects_malformed_timeout_and_unrelated_path_suffix(self):
        cfg = self.config("codex")
        imgskim_setup.init_agent_hooks("codex")
        data = json.loads(cfg.read_text())
        hook = data["hooks"]["PreToolUse"][0]["hooks"][0]
        hook["timeout"] = {"SECRET": 10}
        cfg.write_text(json.dumps(data))
        invalid = invoke_script(CLI, "--doctor", "codex", "--json", check=False)
        self.assertNotEqual(invalid.returncode, 0)
        self.assertNotIn("SECRET", invalid.stdout + invalid.stderr)
        self.assertEqual(json.loads(invalid.stdout)["clients"]["codex"]["status"], "invalid")
        hook.update(timeout=20, command=hook["command"] + ".disabled")
        cfg.write_text(json.dumps(data))
        missing = invoke_script(CLI, "--doctor", "codex", "--json", check=False)
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(json.loads(missing.stdout)["clients"]["codex"]["status"], "missing_script")
        preview = imgskim_setup.init_agent_hooks("codex", dry_run=True)[0]
        self.assertEqual(preview["add"], ["shrink_view_image.py"])
        self.assertEqual(json.loads(cfg.read_text()), data)

    def test_invalid_home_gives_per_client_diagnostics_without_traceback(self):
        home = "~imgskim_missing_user_1358/SECRET"
        before = snapshot(Path.home())
        for action in ("--doctor", "--init", "--uninstall"):
            proc = invoke_script(CLI, action, "all", "--home-dir", home, "--json", check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertNotIn("SECRET", proc.stdout + proc.stderr)
            if action == "--doctor":
                reports = json.loads(proc.stdout)["clients"]
                self.assertEqual(set(reports), {"codex", "claude", "agy"})
                self.assertEqual({info["status"] for info in reports.values()}, {"unreadable"})
        self.assertEqual(snapshot(Path.home()), before)

    def test_failed_second_replace_reports_completed_target_and_backups(self):
        for agent in ("codex", "claude"):
            cfg = self.config(agent)
            cfg.parent.mkdir()
            cfg.write_text('{"user":"SECRET"}')
        replace = os.replace

        def fail_second(src, dst):
            if dst == self.config("claude"):
                raise PermissionError("failed")
            replace(src, dst)

        with patch("os.replace", side_effect=fail_second), self.assertRaises(OSError) as error:
            imgskim_setup.init_agent_hooks("all")
        report = str(error.exception)
        self.assertIn("claude", report)
        self.assertIn("codex", report)
        self.assertNotIn("SECRET", report)
        backups = list(Path.home().rglob("*.bak.*"))
        self.assertEqual(len(backups), 2)
        for backup in backups:
            self.assertIn(str(backup), report)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            self.assertEqual(backup.read_text(), '{"user":"SECRET"}')
        self.assertFalse(list(Path.home().rglob("*.tmp")))
        self.assertEqual(self.config("claude").read_text(), '{"user":"SECRET"}')
        self.assertFalse(self.config("agy").exists())

    def test_doctor_distinguishes_configuration_from_host_and_never_runs_wrappers(self):
        for agent in imgskim_setup.AGENT_SPECS:
            path = self.config(agent)
            missing = invoke_script(CLI, "--doctor", agent, "--json", check=False)
            self.assertEqual(json.loads(missing.stdout)["clients"][agent]["status"], "missing")
            imgskim_setup.init_agent_hooks(agent)
            key = imgskim_setup.AGENT_SPECS[agent]["root_key"]
            original = json.loads(path.read_text())
            for state in ("configured", "wrapped", "duplicate", "invalid", "missing_script"):
                with self.subTest(agent=agent, state=state):
                    data = json.loads(json.dumps(original))
                    event = "PostToolUse" if agent == "claude" else "PreToolUse"
                    hooks = data[key][event][0]["hooks"]
                    if state == "wrapped":
                        hooks[0].update(
                            timeout=1, command=f"env TOKEN=SECRET {hooks[0]['command']} && touch {self.cwd}/called"
                        )
                    elif state == "duplicate":
                        hooks.append(hooks[0].copy())
                    elif state == "invalid":
                        data = ["SECRET"]
                    elif state == "missing_script":
                        hooks[0]["command"] = hooks[0]["command"].replace(str(ROOT), "/missing/SECRET")
                    path.write_text(json.dumps(data))
                    before = snapshot(Path.home())
                    proc = invoke_script(CLI, "--doctor", agent, "--json", check=False)
                    report = json.loads(proc.stdout)["clients"][agent]
                    self.assertEqual(report["status"], state)
                    self.assertEqual((report["trusted"], report["executed"]), ("unknown", "unknown"))
                    self.assertNotIn("SECRET", proc.stdout + proc.stderr)
                    if state in ("invalid", "duplicate", "missing_script"):
                        self.assertNotEqual(proc.returncode, 0)
                    if state == "wrapped":
                        self.assertIn("timeout", proc.stdout)
                        preview = invoke_script(CLI, "--init", agent, "--dry-run")
                        self.assertIn("timeout", preview.stdout)
                        self.assertNotIn("SECRET", preview.stdout)
                        self.assertFalse(imgskim_setup.init_agent_hooks(agent)[0]["changed"])
                    self.assertEqual(snapshot(Path.home()), before)
                    self.assertFalse((self.cwd / "called").exists())
            path.write_text(json.dumps(original))
        text = invoke_script(CLI, "--doctor", "all", check=False).stdout
        for term in ("codex", "claude", "agy", "unknown", "configured"):
            self.assertIn(term, text)

    def test_legacy_agy_group_is_recognized_without_claiming_it(self):
        path = self.config("agy")
        imgskim_setup.init_agent_hooks("agy")
        data = json.loads(path.read_text())
        group = data.pop("imgskim-guard")
        data["user-group"] = group
        path.write_text(json.dumps(data))
        self.assertFalse(imgskim_setup.init_agent_hooks("agy")[0]["changed"])
        self.assertFalse(imgskim_setup.uninstall_agent_hooks("agy")[0]["changed"])
        self.assertEqual(json.loads(path.read_text()), data)
        doctor = invoke_script(CLI, "--doctor", "agy", "--json", check=False)
        self.assertEqual(json.loads(doctor.stdout)["clients"]["agy"]["status"], "configured")

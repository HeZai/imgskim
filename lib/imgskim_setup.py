"""可选的 Agent Hook 配置初始化与卸载工具（幂等、带备份、不覆盖用户已有配置）。"""

import json
import os
import re
import shlex
import shutil
import stat
import time
from pathlib import Path, PurePosixPath, PureWindowsPath

from imgskim_common import absolute_directory, atomic_write, unique_json_object

AGENT_SPECS = {
    "codex": {
        "example": "examples/codex-hooks.json",
        "rel_config": ".codex/hooks.json",
        "root_key": "hooks",
    },
    "claude": {
        "example": "examples/claude-settings-hooks.json",
        "rel_config": ".claude/settings.json",
        "root_key": "hooks",
    },
    "agy": {
        "example": "examples/agy-hooks.json",
        "rel_config": ".gemini/config/hooks.json",
        "root_key": "imgskim-guard",
    },
}

COMMAND_FIELDS = {"command", "commandWindows", "command_windows", "args"}


def _command_script(command, args=None):
    """只识别直接调用一个绝对路径脚本的 Python 命令。"""
    if not isinstance(command, str):
        return None
    if args is None:
        try:
            parts = shlex.split(command)
        except ValueError:
            return None
    elif isinstance(args, list) and all(isinstance(arg, str) for arg in args):
        parts = [command, *args]
    else:
        return None
    if len(parts) == 2:
        exe = PureWindowsPath(parts[0])
        if parts[0] not in ("python3", "/usr/bin/python3", "python", "python.exe") and not (
            exe.is_absolute() and exe.name.lower() in ("python.exe", "python3.exe")
        ):
            return None
    elif len(parts) != 3 or parts[:2] != ["py", "-3"]:
        return None
    # 模板占位符始终按 POSIX 解析，不能交给 Windows 的 os.path.isabs。
    win_path = PureWindowsPath(parts[-1])
    if win_path.is_absolute():
        return win_path
    path = PurePosixPath(parts[-1])
    return path if path.is_absolute() else None


def _hook_script(hook):
    """有多个平台命令时，只管理指向同一脚本的条目，保留自定义覆盖。"""
    if not isinstance(hook, dict) or hook.get("type") != "command":
        return None
    script = _command_script(hook.get("command"), hook.get("args"))
    for key in ("commandWindows", "command_windows"):
        if key in hook and _command_script(hook[key]) != script:
            return None
    return script


def _script_readable(script):
    """解析命令时保留原平台路径，只有本机文件检查才用实际路径。"""
    return Path(script).is_file() and os.access(script, os.R_OK)


def _legacy_windows_hook(item, script):
    """仅升级旧安装器生成的 Windows 命令，不接管自定义参数和平台覆盖。"""
    return (
        isinstance(script, PureWindowsPath)
        and item.get("type") == "command"
        and not item.keys() & {"args", "commandWindows", "command_windows"}
        and item["command"] == shlex.join(["python3", str(script)])
    )


def _managed_hook(item, script, template):
    if _hook_script(item) != script:
        return False
    # 同一脚本可有不同的启动器、引号或平台命令，用户改过的超时等设置必须保留。
    settings = {key: value for key, value in item.items() if key not in COMMAND_FIELDS}
    if isinstance(script, PureWindowsPath) and settings == {"type": "command"}:
        return True
    return settings == {key: value for key, value in template.items() if key not in COMMAND_FIELDS}


def _render_example(example_path, repo_root):
    template = json.loads(Path(example_path).read_text(encoding="utf-8"))
    windows = isinstance(repo_root, PureWindowsPath)
    launcher = ["py", "-3"] if windows and shutil.which("py") else ["python"]
    # Windows 上 Claude 使用 Git Bash 或 PowerShell，双引号内仍会展开变量和命令。
    use_args = (
        windows
        and Path(example_path).name == Path(AGENT_SPECS["claude"]["example"]).name
        and any(char in str(repo_root) for char in "$`")
    )
    for events in template.values():
        for groups in events.values():
            for group in groups:
                for hook in group["hooks"]:
                    script = _hook_script(hook)
                    if script is None:
                        raise ValueError(f"无法识别 Hook 模板命令：{example_path}")
                    target = (repo_root / script.relative_to("/path/to/imgskim")).as_posix()
                    hook["command"] = shlex.join(["python3", target])
                    if not windows:
                        hook.pop("commandWindows", None)
                    elif use_args:
                        hook["command"] = launcher[0]
                        hook["args"] = [*launcher[1:], target]
                    else:
                        key = "commandWindows" if "commandWindows" in hook else "command"
                        hook[key] = f'{" ".join(launcher)} "{target}"'
    return template


def _read_config(path, home, key):
    """拒绝穿越配置子目录链接，在内存中验证目标事件的完整结构。"""
    for parent in path.parents:
        if parent == home:
            break
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise PermissionError("配置父目录无效或为软链接")
    try:
        st = path.lstat()
    except FileNotFoundError:
        return {}, None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise PermissionError("配置必须是独立普通文件")
    raw = path.read_bytes()
    try:
        data = json.loads(raw, object_pairs_hook=unique_json_object)
        # 诊断和预检都拒绝不可写回 UTF-8 JSON 的代理字符和非有限数值。
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise ValueError("无法解析 JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get(key, {}), dict):
        raise ValueError(f"配置顶层和 {key} 必须为 JSON 对象")
    for groups in data.get(key, {}).values():
        if not isinstance(groups, list):
            raise ValueError("事件必须为数组")
        for group in groups:
            if (
                not isinstance(group, dict)
                or not isinstance(group.get("hooks"), list)
                or not isinstance(group.get("matcher", ""), str)
            ):
                raise ValueError("Hook 组格式错误")
            for hook in group["hooks"]:
                if not isinstance(hook, dict) or not isinstance(hook.get("type"), str):
                    raise ValueError("Hook 条目格式错误")
                if "timeout" in hook and type(hook["timeout"]) not in (int, float):
                    raise ValueError("Hook timeout 必须为数字")
                if hook["type"] == "command" and (
                    not isinstance(hook.get("command"), str) or not hook["command"].strip()
                ):
                    raise ValueError("Hook 命令格式错误")
    return data, raw


def _references(hook, script):
    """静态识别同脚本包装，绝不求值或执行命令。"""
    if hook.get("type") != "command":
        return False
    paths = {str(script), script.as_posix()}
    args = hook.get("args")
    if isinstance(args, list) and any(arg in args for arg in paths):
        return True
    for key in ("command", "commandWindows", "command_windows"):
        command = hook.get(key)
        if not isinstance(command, str):
            continue
        try:
            if paths.intersection(shlex.split(command)):
                return True
        except ValueError:
            pass
        # sh -c 等包装会把整个命令放在同一参数，脚本路径仍需有完整边界。
        if any(re.search(r"""(?:^|[\s"'=])""" + re.escape(p) + r"""(?=$|[\s"';&|)])""", command) for p in paths):
            return True
    return False


def _assess(data, key, template):
    """按示例逐项列出需添加和需保留的脚本，不回显用户命令。"""
    sections = [data.get(key, {})]
    if key == "imgskim-guard":
        sections.extend(value for name, value in data.items() if name != key and isinstance(value, dict))
    add, keep, warnings = [], [], []
    states = set()
    for event, templates in template.items():
        for tpl in templates:
            existing = [
                h
                for section in sections
                if isinstance(section.get(event), list)
                for g in section[event]
                if isinstance(g, dict) and g.get("matcher") == tpl["matcher"] and isinstance(g.get("hooks"), list)
                for h in g["hooks"]
                if isinstance(h, dict) and isinstance(h.get("command"), str)
            ]
            for hook in tpl["hooks"]:
                script = _hook_script(hook)
                name = script.name
                if not _script_readable(script):
                    states.add("missing_script")
                    warnings.append(f"{name} 缺失或不可读，请检查仓库位置")
                matches = []
                for item in existing:
                    direct = _hook_script(item)
                    if direct and direct != script:
                        if (direct.name == name or direct.name.startswith(name + ".")) and not _script_readable(direct):
                            states.add("missing_script")
                            warnings.append(f"{name} 其他配置指向无效路径，请核对安装位置")
                        continue
                    if not direct and not _references(item, script):
                        continue
                    matches.append(item)
                    if direct != script:
                        states.add("wrapped")
                        warnings.append(f"{name} 可能由包装命令调用，请手动核实，已保留原规则")
                    elif _legacy_windows_hook(item, script):
                        states.add("legacy")
                        warnings.append(f"{name} 使用旧版 Windows 命令，请用 --init all --dry-run 预览更新或手动核对")
                    timeout = item.get("timeout")
                    if timeout is not None and (type(timeout) not in (int, float) or timeout < hook["timeout"]):
                        warnings.append(f"{name} 请核对 timeout，示例为 {hook['timeout']} 秒，保留现有设置")
                if len(matches) > 1:
                    states.add("duplicate")
                    warnings.append(f"{name} 重复配置，请核对同一 matcher 下的命令")
                (keep if matches else add).append(name)
    status = next(
        (s for s in ("missing_script", "duplicate", "legacy", "wrapped") if s in states),
        "partial" if add and keep else "missing" if add else "configured",
    )
    return dict(
        status=status,
        add=add,
        keep=keep,
        warnings=warnings,
        ok=not add and not states.intersection({"missing_script", "duplicate", "legacy"}),
    )


def diagnose_agent_hooks(target, *, repo_root=None, home_dir=None):
    """只读诊断静态配置。宿主信任和实际改写必须在客户端核实。"""
    checks = {}
    hints = {
        "codex": "在 Codex 的 /hooks 中核对启用与信任，用 view_image 检查实际路径",
        "claude": "在 Claude Code 的 /hooks 中核对规则，检查 Read 和 MCP 实际返回",
        "agy": "在 AGY 核对启用状态及 read_file 的 MediaResolution 和会话媒体",
    }
    for agent in _resolve_targets(target):
        try:
            home, path, key, template = _location(agent, repo_root, home_dir)
            data, _ = _read_config(path, home, key)
            info = _assess(data, key, template)
        except (OSError, ValueError) as exc:
            info = dict(
                status="invalid" if isinstance(exc, ValueError) else "unreadable",
                ok=False,
                warnings=["请检查配置结构、路径和读取权限"],
            )
        checks[agent] = dict(info, trusted="unknown", executed="unknown", hint=hints[agent])
    return checks


def _update_section(section, template, uninstall, to_add):
    added = removed = 0
    updated = []
    for event, templates in template.items():
        groups = section.get(event, [])
        for tpl in templates:
            matches = [group for group in groups if group.get("matcher") == tpl["matcher"]]
            for hook in tpl["hooks"]:
                script = _hook_script(hook)
                if not uninstall:
                    if not _script_readable(script):
                        raise PermissionError("Hook 脚本缺失或不可读")
                    if script.name in to_add:
                        # 单独追加，避免卸载时无法识别用户原有的空组。
                        section.setdefault(event, groups).append(dict(tpl, hooks=[hook]))
                        added += 1
                    elif isinstance(script, PureWindowsPath):
                        existing = (item for group in matches for item in group["hooks"])
                        for item in existing:
                            if _legacy_windows_hook(item, script):
                                item.update({k: v for k, v in hook.items() if k in COMMAND_FIELDS})
                                updated.append(script.name)
                    continue
                for group in matches:
                    kept = [h for h in group["hooks"] if not _managed_hook(h, script, hook)]
                    count = len(group["hooks"]) - len(kept)
                    if not count:
                        continue
                    removed += count
                    if not kept and not group.keys() - tpl.keys():
                        groups.remove(group)
                    else:
                        group["hooks"] = kept
                    if not groups:
                        del section[event]
    return added, removed, updated


def _previous_section(path, home, key):
    """最近的同名备份仅用于辨认安装前已有的空对象和空数组，不恢复命令。"""
    prefix = f"{path.name}.bak."
    candidates = (
        p for p in path.parent.glob(prefix + "*") if re.fullmatch(r"\d{8}-\d{6}(?:\.\d+)?", p.name[len(prefix) :])
    )
    try:
        latest = max(candidates, key=lambda p: p.lstat().st_mtime_ns, default=None)
        if latest:
            data, _ = _read_config(latest, home, key)
            return data.get(key)
    except (OSError, ValueError):
        pass
    return None


def _write_backup(config_path, content):
    """修改已有配置文件前先创建带时间戳的私有备份。"""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    backup = config_path.with_name(f"{config_path.name}.bak.{stamp}")
    counter = 1
    while backup.exists() or backup.is_symlink():
        backup = config_path.with_name(f"{config_path.name}.bak.{stamp}.{counter}")
        counter += 1
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    except OSError:
        backup.unlink(missing_ok=True)
        raise
    return backup


def _resolve_targets(target):
    if target == "all":
        return ["codex", "claude", "agy"]
    if target in AGENT_SPECS:
        return [target]
    raise ValueError(f"不支持的 Agent 目标：{target}（可选：codex, claude, agy, all）")


def _location(agent, repo_root, home_dir):
    if home_dir is not None and not str(home_dir).strip():
        raise ValueError("--home-dir 不能为空")
    root = Path(repo_root).resolve() if repo_root else Path(__file__).resolve().parents[1]
    try:
        home = absolute_directory(home_dir if home_dir is not None else "~").resolve()
    except RuntimeError as exc:
        raise PermissionError("无法解析配置主目录") from exc
    spec = AGENT_SPECS[agent]
    key = spec["root_key"]
    return home, home / spec["rel_config"], key, _render_example(root / spec["example"], root)[key]


def _configure(target, repo_root, home_dir, dry_run, uninstall):
    plans = []
    for agent in _resolve_targets(target):
        path = Path(AGENT_SPECS[agent]["rel_config"])
        try:
            home, path, key, template = _location(agent, repo_root, home_dir)
            data, raw = _read_config(path, home, key)
            section = data.get(key, {})
            events = set(section)
            assessment = _assess(data, key, template)
            added, removed, updated = _update_section(section, template, uninstall, assessment["add"])
            if added:
                data[key] = section
            emptied = events - section.keys()
            if removed and emptied:
                previous = _previous_section(path, home, key)
                for event in emptied:
                    if previous is not None and previous.get(event) == []:
                        section[event] = []
                if not section and previous != {}:
                    del data[key]
            changed = bool(added or removed or updated)
            if changed:
                parent = next(p for p in path.parents if p.exists())
                if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
                    raise PermissionError("配置目录不可写")
            content = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        except (OSError, ValueError) as exc:
            error = OSError if isinstance(exc, OSError) else ValueError
            raise error(f"[{agent}] 预检失败，配置尚未更改。{path} {exc}") from exc
        result: dict = dict(
            agent=agent, config=str(path), changed=changed, dry_run=dry_run, backup=None, added=added, removed=removed
        )
        result["warnings"] = assessment["warnings"]
        if not uninstall:
            result.update(
                add=assessment["add"], update=updated, keep=[n for n in assessment["keep"] if n not in updated]
            )
        plans.append((result, path, raw, content))

    written = []
    backups = []
    for result, path, raw, content in plans:
        if dry_run or not result["changed"]:
            continue
        try:
            if raw is not None:
                if path.is_symlink() or path.read_bytes() != raw:
                    raise PermissionError("配置在预检后发生变化")
                result["backup"] = str(_write_backup(path, raw))
                backups.append(result["backup"])
            elif path.is_symlink() or path.exists():
                raise FileExistsError("配置在预检后出现")
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, content)
            written.append(result["agent"])
        except OSError as exc:
            raise OSError(
                f"[{result['agent']}] 写入失败 {path} ({exc})。已写入 {', '.join(written) or '无'}。可恢复备份 {', '.join(backups) or '无'}"
            ) from exc
    return [result for result, *_ in plans]


def init_agent_hooks(target, *, repo_root=None, home_dir=None, dry_run=False):
    """预检后为指定客户端添加缺失的 Hook。"""
    return _configure(target, repo_root, home_dir, dry_run, uninstall=False)


def uninstall_agent_hooks(target, *, repo_root=None, home_dir=None, dry_run=False):
    """预检后只删除本仓库管理的 Hook。"""
    return _configure(target, repo_root, home_dir, dry_run, uninstall=True)

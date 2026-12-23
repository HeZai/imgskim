"""可选的 Agent Hook 配置初始化与卸载工具（幂等、带备份、不覆盖用户已有配置）。"""

import json
import os
import re
import shlex
import stat
import time
from pathlib import Path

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


def _hook_script(hook):
    """只识别新旧示例中的 Python 直调命令，保留包装命令和自定义参数。"""
    if not isinstance(hook, dict) or hook.get("type") != "command" or not isinstance(hook.get("command"), str):
        return None
    try:
        args = shlex.split(hook["command"])
    except ValueError:
        return None
    if len(args) != 2 or args[0] not in ("python3", "/usr/bin/python3"):
        return None
    return Path(args[1]) if os.path.isabs(args[1]) else None


def _render_example(example_path, repo_root):
    template = json.loads(Path(example_path).read_text(encoding="utf-8"))
    for events in template.values():
        for groups in events.values():
            for group in groups:
                for hook in group["hooks"]:
                    script = _hook_script(hook)
                    if script is None:
                        raise ValueError(f"无法识别 Hook 模板命令：{example_path}")
                    relative = script.relative_to("/path/to/imgskim")
                    hook["command"] = shlex.join(["python3", str(repo_root / relative)])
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
    try:
        if str(script) in shlex.split(hook["command"]):
            return True
    except ValueError:
        pass
    # sh -c 等包装会把整个命令放在同一参数，脚本路径仍需有完整边界。
    return bool(re.search(r"""(?:^|[\s"'=])""" + re.escape(str(script)) + r"""(?=$|[\s"';&|)])""", hook["command"]))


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
                if not script.is_file() or not os.access(script, os.R_OK):
                    states.add("missing_script")
                    warnings.append(f"{name} 缺失或不可读，请检查仓库位置")
                matches = []
                for item in existing:
                    direct = _hook_script(item)
                    if direct and direct != script:
                        if (direct.name == name or direct.name.startswith(name + ".")) and not direct.is_file():
                            states.add("missing_script")
                            warnings.append(f"{name} 其他配置指向无效路径，请核对安装位置")
                        continue
                    if not direct and not _references(item, script):
                        continue
                    matches.append(item)
                    if direct != script:
                        states.add("wrapped")
                        warnings.append(f"{name} 可能由包装命令调用，请手动核实，已保留原规则")
                    timeout = item.get("timeout")
                    if timeout is not None and (type(timeout) not in (int, float) or timeout < hook["timeout"]):
                        warnings.append(f"{name} 请核对 timeout，示例为 {hook['timeout']} 秒，保留现有设置")
                if len(matches) > 1:
                    states.add("duplicate")
                    warnings.append(f"{name} 重复配置，请核对同一 matcher 下的命令")
                (keep if matches else add).append(name)
    status = next(
        (s for s in ("missing_script", "duplicate", "wrapped") if s in states),
        "partial" if add and keep else "missing" if add else "configured",
    )
    return dict(
        status=status,
        add=add,
        keep=keep,
        warnings=warnings,
        ok=not add and not states.intersection({"missing_script", "duplicate"}),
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
    for event, templates in template.items():
        groups = section.get(event, [])
        for tpl in templates:
            matches = [group for group in groups if group.get("matcher") == tpl["matcher"]]
            for hook in tpl["hooks"]:
                script = _hook_script(hook)
                if not uninstall:
                    if not script.is_file() or not os.access(script, os.R_OK):
                        raise PermissionError("Hook 脚本缺失或不可读")
                    if script.name in to_add:
                        # 单独追加，避免卸载时无法识别用户原有的空组。
                        section.setdefault(event, groups).append(dict(tpl, hooks=[hook]))
                        added += 1
                    continue
                for group in matches:
                    # 允许旧版 Python 路径和不同引号，其他设置必须与模板完全一致。
                    kept = [
                        h for h in group["hooks"] if _hook_script(h) != script or h != dict(hook, command=h["command"])
                    ]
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
    return added, removed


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
            added, removed = _update_section(section, template, uninstall, assessment["add"])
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
            changed = bool(added or removed)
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
            result.update(add=assessment["add"], keep=assessment["keep"])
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

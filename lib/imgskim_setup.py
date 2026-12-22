"""可选的 Agent Hook 配置初始化与卸载工具（幂等、带备份、不覆盖用户已有配置）。"""

import json
import os
import shlex
import stat
import time
from pathlib import Path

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


def _merge_event_groups(existing_groups, template_groups):
    """将模板 Hook 幂等合并进已有事件组，保留所有非 imgskim 用户配置。"""
    merged = [dict(g) if isinstance(g, dict) else g for g in existing_groups]
    changed = False

    for tpl_group in template_groups:
        matcher = tpl_group.get("matcher")
        tpl_hooks = tpl_group.get("hooks") or []
        matches = [
            grp
            for grp in merged
            if isinstance(grp, dict) and grp.get("matcher") == matcher and isinstance(grp.get("hooks"), list)
        ]
        if not matches:
            merged.append(json.loads(json.dumps(tpl_group)))
            changed = True
            continue
        installed = {_hook_script(h) for grp in matches for h in grp["hooks"]}
        for hook in tpl_hooks:
            script = _hook_script(hook)
            if script not in installed:
                matches[0]["hooks"].append(dict(hook))
                installed.add(script)
                changed = True

    return merged, changed


def _remove_imgskim_groups(existing_groups, template_groups):
    """仅移除由 imgskim 管理的 Hook 条目，保留用户的其他配置。"""
    kept_groups = []
    removed_count = 0
    for grp in existing_groups:
        if not isinstance(grp, dict) or not isinstance(grp.get("hooks"), list):
            kept_groups.append(grp)
            continue
        managed = {
            _hook_script(hook)
            for template in template_groups
            if template.get("matcher") == grp.get("matcher")
            for hook in template["hooks"]
        }
        kept_hooks = [h for h in grp["hooks"] if _hook_script(h) not in managed]
        removed_count += len(grp["hooks"]) - len(kept_hooks)
        if kept_hooks or not grp["hooks"]:
            new_grp = dict(grp)
            new_grp["hooks"] = kept_hooks
            kept_groups.append(new_grp)
    return kept_groups, removed_count


def _write_backup(config_path):
    """修改已有配置文件前先创建带时间戳的私有备份。"""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    backup = config_path.with_name(f"{config_path.name}.bak.{stamp}")
    counter = 1
    while backup.exists():
        backup = config_path.with_name(f"{config_path.name}.bak.{stamp}.{counter}")
        counter += 1
    content = config_path.read_bytes()
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    except OSError:
        backup.unlink(missing_ok=True)
        raise
    return backup


def _atomic_write_json(config_path, data):
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_name(f".{config_path.name}.{os.getpid()}.tmp")
    raw = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    mode = 0o600
    if config_path.exists():
        try:
            mode = stat.S_IMODE(config_path.stat().st_mode)
        except OSError:
            mode = 0o600
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(raw)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, config_path)


def _resolve_targets(target):
    if target == "all":
        return ["codex", "claude", "agy"]
    if target in AGENT_SPECS:
        return [target]
    raise ValueError(f"不支持的 Agent 目标：{target}（可选：codex, claude, agy, all）")


def init_agent_hooks(target, *, repo_root=None, home_dir=None, dry_run=False):
    """为指定 Agent 幂等合并 imgskim Hook 配置。"""
    root = Path(repo_root).resolve() if repo_root else Path(__file__).resolve().parents[1]
    home = Path(home_dir).expanduser().resolve() if home_dir else Path.home().resolve()
    results = []

    for agent in _resolve_targets(target):
        spec = AGENT_SPECS[agent]
        config_path = home / spec["rel_config"]
        root_key = spec["root_key"]
        template = _render_example(root / spec["example"], root)

        if config_path.is_symlink():
            raise PermissionError(f"拒绝修改软链接配置文件：{config_path}")

        if config_path.exists():
            current = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(current, dict):
                raise ValueError(f"配置文件顶层必须为 JSON 对象：{config_path}")
        else:
            current = {}

        updated = json.loads(json.dumps(current))
        section = updated.get(root_key)
        if section is None:
            section = {}
        elif not isinstance(section, dict):
            raise ValueError(f"配置字段 {root_key} 必须为 JSON 对象：{config_path}")

        changed = False
        for event_name, tpl_groups in template[root_key].items():
            existing_groups = section.get(event_name)
            if existing_groups is None:
                existing_groups = []
            elif not isinstance(existing_groups, list):
                raise ValueError(f"配置字段 {root_key}.{event_name} 必须为数组：{config_path}")
            merged, event_changed = _merge_event_groups(existing_groups, tpl_groups)
            section[event_name] = merged
            changed = changed or event_changed

        updated[root_key] = section
        backup_path = None
        if changed and not dry_run:
            if config_path.exists():
                backup_path = str(_write_backup(config_path))
            _atomic_write_json(config_path, updated)

        results.append(
            {
                "agent": agent,
                "config": str(config_path),
                "changed": changed,
                "dry_run": bool(dry_run),
                "backup": backup_path,
            }
        )
    return results


def uninstall_agent_hooks(target, *, repo_root=None, home_dir=None, dry_run=False):
    """从指定 Agent 配置中安全移除 imgskim Hook 条目，保留所有用户配置。"""
    root = Path(repo_root).resolve() if repo_root else Path(__file__).resolve().parents[1]
    home = Path(home_dir).expanduser().resolve() if home_dir else Path.home().resolve()
    results = []

    for agent in _resolve_targets(target):
        spec = AGENT_SPECS[agent]
        config_path = home / spec["rel_config"]
        root_key = spec["root_key"]

        if config_path.is_symlink():
            raise PermissionError(f"拒绝修改软链接配置文件：{config_path}")

        if not config_path.exists():
            results.append(
                {
                    "agent": agent,
                    "config": str(config_path),
                    "changed": False,
                    "removed": 0,
                    "dry_run": bool(dry_run),
                    "backup": None,
                }
            )
            continue

        current = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(current, dict):
            raise ValueError(f"配置文件顶层必须为 JSON 对象：{config_path}")

        updated = json.loads(json.dumps(current))
        section = updated.get(root_key)
        removed_total = 0
        if isinstance(section, dict):
            template = _render_example(root / spec["example"], root)
            for event_name, tpl_groups in template[root_key].items():
                groups = section.get(event_name)
                if not isinstance(groups, list) or not groups:
                    continue
                kept, removed = _remove_imgskim_groups(groups, tpl_groups)
                removed_total += removed
                if kept:
                    section[event_name] = kept
                else:
                    del section[event_name]
            if not section:
                del updated[root_key]

        changed = removed_total > 0
        backup_path = None
        if changed and not dry_run:
            backup_path = str(_write_backup(config_path))
            _atomic_write_json(config_path, updated)

        results.append(
            {
                "agent": agent,
                "config": str(config_path),
                "changed": changed,
                "removed": removed_total,
                "dry_run": bool(dry_run),
                "backup": backup_path,
            }
        )
    return results

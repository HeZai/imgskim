# imgskim

[English](./README.md) | 简体中文

**别再让 Coding Agent 在每一轮对话里反复重传几 MB 的 PNG 了。**

Prompt Caching 只省 Token 费用，不省上行流量。无状态 HTTP 重放机制下，会话里的内联 Base64 截图每一轮都会全量重新上传；又因为图片“字节重、Token 轻”，往往在触发 Auto-compact 之前，代理流量或请求体积就已经爆掉。

`imgskim` 是一套零第三方依赖（Python 3.9+ 标准库）的 CLI 与 Hooks 工具集，面向 **Codex**、**Claude Code** 和 **Antigravity (AGY)**：自动为 Agent 提供轻量 WebP 临时副本（**原图零改动**）、拦截未落盘的内联 `fullPage` 整页截图，并为读图设置合理的默认分辨率。

## 本地实测压缩数据

本机 macOS 实测（`cwebp 1.6.0`，模拟桌面 App 极简 `PATH` 环境）：

| 样本 | 模式 / 分级 | 分辨率变化 | 压缩前后体积 | 降幅 |
| :--- | :--- | :--- | :--- | :---: |
| 真实 720p PNG | 普通档 (`1280px, q78`) | `1280×720 → 1280×720` | `1,229 KiB → 43 KiB` | **-96.5%（28.4×）** |
| 真实高清 PNG | 普通档 (`1280px, q78`) | `1376×768 → 1280×715` | `2,094 KiB → 173 KiB` | **-91.7%（12.1×）** |
| 真实多格拼图 (Contact Sheet) | 细节档 (`2048px, q85`) | `1952×728 → 1952×728` | `3,041 KiB → 230 KiB` | **-92.4%（13.2×）** |
| 高熵 Retina PNG（最坏压测） | 普通档 (`1280px, q78`) | `3024×1964 → 1280×832` | `5,177 KiB → 508 KiB` | **-90.2%（10.2×）** |
| Claude MCP `take_screenshot` (Base64) | PostToolUse (`shrink`) | `1376×768 → 1280×715` | `2,791 KiB → 231 KiB` | **-91.7%** |
| Claude MCP `computer-use` (Base64) | PostToolUse (`--no-resize`) | `1376×768 → 1376×768` | `2,791 KiB → 309 KiB` | **-88.9%（坐标零偏移）** |

> **多轮重放测算（30 轮对话引入 10 张图 = 255 次无状态重传）：**裸传 Retina PNG `~1.0 GB` → `1280px` WebP `~40 MB`（**-96%**）→ 叠加 Subagent 隔离 `~4.8 MB`（**直降 212 倍**）。

## 包含组件

| 组件 | 适用端 | 作用 |
| :--- | :--- | :--- |
| `bin/imgskim` | 共享核心 CLI | 将大图转为私有缓存副本，保留原图。优先使用 `cwebp`，可回退到 macOS `sips` JPEG 或 `ffmpeg` WebP。[缓存自动清理](#缓存清理)默认关闭。 |
| `hooks/codex/shrink_view_image.py` | Codex `PreToolUse` | 拦截 `view_image`，将大图路径重写为轻量 WebP 副本。 |
| `hooks/claude/shrink_read_image.py` | Claude Code `PostToolUse` | 只压缩 `Read` 已获准返回的图片，保留原路径的权限检查。 |
| `hooks/claude/shrink_mcp_image.py` | Claude Code `PostToolUse` | 通过 `updatedToolOutput` 压缩 MCP 返回的大 Base64 图片；`computer` 类工具自动 `--no-resize` 防止点击坐标偏移。 |
| `hooks/shared/guard_fullpage.py` | Codex & Claude `PreToolUse` | 阻止未传落盘路径（`filePath`/`filename`）的内联 `fullPage` 整页截图。 |
| `hooks/agy/image_guard.py` | Antigravity `PreToolUse` | `read_file` 未显式指定 `MediaResolution` 时默认设为 `low`（命中细节关键词设为 `medium`）；显式指定 `medium`/`high` 永远放行。 |

## 快速开始

1. **安装 `cwebp`（推荐，启用 WebP）：**

```bash
# macOS
brew install webp

# Debian / Ubuntu
sudo apt install webp
```

2. **克隆仓库并链接 CLI：**

```bash
git clone https://github.com/HeZai/imgskim.git ~/app/imgskim
~/app/imgskim/scripts/install.sh
```

3. **启用 Hooks**：将 [`examples/`](./examples/) 中对应的配置片段合并到本机配置（将其中的 `/path/to/imgskim` 替换为实际路径）：

- **Codex**：`~/.codex/hooks.json` ← [`examples/codex-hooks.json`](./examples/codex-hooks.json)
- **Claude Code**：`~/.claude/settings.json` ← [`examples/claude-settings-hooks.json`](./examples/claude-settings-hooks.json)
- **Antigravity**：`~/.gemini/config/hooks.json` ← [`examples/agy-hooks.json`](./examples/agy-hooks.json)
- **Chrome DevTools MCP**（推荐搭配使用）：参考 [`examples/chrome-devtools-mcp.json`](./examples/chrome-devtools-mcp.json)，直接从源头输出 `1280×720` WebP。

完成后重启或新开 Agent 会话生效。

## 配置与旁路

- **单文件跳过压缩**：文件名包含 `.orig.`（如 `frame.orig.png`）即可原图直出。
- **细节保留档（`2048px, q85`）**：路径包含 `contact, sheet, grid, sprite, review, delivery, compare, diff` 时自动放宽尺寸与画质，保留多宫格拼图和对比图细节。
- **常用环境变量**：

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `IMGSKIM_MAX_EDGE` / `IMGSKIM_QUALITY` | `1280` / `78` | 普通档最大长边与编码质量 |
| `IMGSKIM_DETAIL_MAX_EDGE` / `IMGSKIM_DETAIL_QUALITY` | `2048` / `85` | 细节/拼图档最大长边与编码质量 |
| `IMGSKIM_EXTRA_KEYWORDS` | *(空)* | 逗号分隔的额外细节关键词（同时作用于细节档与 AGY `medium`） |
| `IMGSKIM_MCP_MODE` | `shrink` | 设为 `offload` 时将每张 MCP 图片替换为落盘路径。小图、编码失败或压缩无收益时保存原始字节。落盘失败时返回错误提示 |
| `IMGSKIM_FULLPAGE_ACTION` | `block` | 设为 `warn` 时对内联 `fullPage` 仅提醒不拦截 |

## 缓存清理

**自动清理默认关闭。** CLI 和 Codex 生成的压缩副本、Claude MCP 的 `offload` 文件都保存在当前用户的私有目录中。目录权限为 `0700`，文件权限为 `0600`。Claude 内联转码的临时文件会在本次调用结束时释放。

| 环境变量 | 默认值 | 作用 |
| :--- | :--- | :--- |
| `IMGSKIM_CACHE_CLEANUP` | `0` | 设为 `1` 启用自动清理 |
| `IMGSKIM_CACHE_TTL_HOURS` | `24` | 保留小时数，须为正整数。无效值会跳过清理。单独设置时长不会开启清理 |
| `IMGSKIM_CACHE_DIR` | 系统临时目录 | 缓存父目录，实际文件位于其下的 `imgskim-<UID>/` |

以下配置会启用自动清理，保留最近 72 小时的文件。

```bash
export IMGSKIM_CACHE_CLEANUP=1
export IMGSKIM_CACHE_TTL_HOURS=72
```

在启动 CLI 或 Agent 的环境中设置这些变量。每次查询压缩缓存或保存 `offload` 图片时，程序按文件修改时间清理最多 50 个过期文件，无需后台任务。它只处理专用目录中符合命名规则的 `skim-` 和 `mcp-` 普通文件，跳过当前输入、符号链接和子目录。

清理后，先前返回的路径可能失效。系统也可能独立清理临时目录，长期需要的图片请另行保存。

## 开源协议

[MIT](./LICENSE)

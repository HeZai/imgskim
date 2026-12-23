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

## 包含组件与各 Agent Hook 支持范围

不同 Agent 上游协议支持的 Hook 能力不同，`imgskim` 仅在上游协议明确支持的范围内对齐：

| 组件 | 适用端与协议范围 | 作用 |
| :--- | :--- | :--- |
| `bin/imgskim` | 共享核心 CLI（`lib/imgskim_core.py`） | 支持单文件与批量/目录压缩、`--dry-run`、安全 `--output-dir`、`--doctor`、`--cache-status`/`--cache-clean`、`--stats` 及 `--init`/`--uninstall`，原图零改动。 |
| `hooks/codex/shrink_view_image.py` | Codex `PostToolUse`（`image_genimagegen`）和 `PreToolUse`（`view_image`） | 生成或编辑后缓存预览。读图仅处理 `cwd` 内本地图片和当前会话生图，改写时配对返回 `permissionDecision: "allow"` 与 `updatedInput`。跳过远程目标、`review_only`、越界软链接及无法确认的工作目录。 |
| `hooks/claude/shrink_read_image.py` | Claude Code `PostToolUse`（`Read`） | 只压缩 `Read` 已获准返回的图片，不重新读取磁盘原文件；先校验 MIME，对含可信尺寸的小 JPEG/WebP 快速跳过。 |
| `hooks/claude/shrink_mcp_image.py` | Claude Code `PostToolUse`（MCP） | 通过 `updatedToolOutput` 压缩 MCP 返回的 Base64 图片，多图支持有界并发（保序、共享总预算、单图失败回退）；`computer` 类工具自动 `--no-resize` 保持点击坐标不变。 |
| `hooks/shared/guard_fullpage.py` | Codex & Claude `PreToolUse` | 阻止（或提醒）未传落盘路径（`filePath`/`filename`）的内联 `fullPage` 整页截图。 |
| `hooks/agy/image_guard.py` | Antigravity `PostToolUse`（`generate_image`）和 `PreToolUse`（`read_file`/`view_file`） | 生成或编辑后缓存预览，回看生图时仅在 `low` 档使用副本。读图默认 `low`，命中细节关键词时默认 `medium`，保留显式分辨率和其余 `ImageOptions`。 |

### 内置生图、编辑与会话缓存

升级后重新运行 `imgskim --init codex` 和 `imgskim --init agy` 补齐生图 Hook，在 Codex 的 `/hooks` 中检查新增命令。生成或编辑成功后，Hook 为本次落盘的图片生成私有预览。未命中缓存时，回看也可按需生成。只有实际采用的预览计入节省统计。

- **Codex** 识别 `$CODEX_HOME/generated_images/<session_id>/`（默认位于 `~/.codex`）和 `<cwd>/generated_images/`。按最近图片编辑可能选中刚回看的图片，因此生图 PNG 只使用原尺寸无损 WebP，保留透明像素的 RGB。指定 `detail: "original"`、`"high"` 或通过软链接、含 `..` 的别名访问生图时，保留原图路径。Codex 也会跳过有多个硬链接的文件，因为单凭读取路径无法确定其来源。
- **AGY** 识别 `~/.gemini/antigravity*/brain/<会话 ID>/` 下的生图，包括 `image-generator` 子代理保存到主会话的图片。JPEG 的 `low` 预览可有损压缩和缩放。即使生图不超过 200,000 字节也会尝试编码，至少节省 5% 才采用。`medium`、`high` 使用原图。编辑请引用原始保存路径。两端均保留原图和编辑参考图参数。
- **生图 PNG** 仅处理 8 位静态图，使用 `cwebp -z 7 -exact` 和独立缓存。缺少 `cwebp`、显式配置外部 `IMGSKIM_BIN`、超时或节省不足 5% 时保留原图。

[Codex](https://learn.chatgpt.com/docs/hooks#posttooluse) 和 [AGY](https://antigravity.google/docs/hooks/#posttooluse) 的 Hook 保留首次返回的内联图片。**节省的是后续回看的图片字节**。imgskim 不改写既有会话历史和提示缓存键，服务端是否命中缓存由平台决定。

一次真实会话回归中，两端都完成了生成、回看、引用原图编辑和再次回看。Codex CLI 0.179.0 的首张 PNG 从 3,238,320 降到 2,111,804 字节（−34.8%），AGY 1.6.2 通过 ACP 回看的首张 JPEG 从 790,067 降到 102,766 字节（−87.0%）。两端编辑后均观察到上下文缓存命中。

## 编码器支持与 Linux 回退说明

| 编码器 | 输出格式 | 直接支持的输入格式 | 说明 |
| :--- | :--- | :--- | :--- |
| `cwebp`（推荐） | `.webp` | PNG、JPEG、WebP、TIFF（取决于构建） | 可通过 `brew install webp` 或 `apt install webp` 安装。若构建不支持 TIFF，macOS 会先用 `sips` 解码。 |
| `sips`（macOS 原生） | `.jpg`（或供 `cwebp` 预解码为 PNG） | PNG、JPEG、WebP、GIF、BMP、TIFF、HEIC、HEIF | macOS 缺 `cwebp` 时的自动回退，也用于预解码 HEIC/GIF/BMP。 |
| `ffmpeg`（Linux/macOS 回退） | `.webp` | PNG、JPEG、WebP、GIF、BMP、TIFF | 先校验图片头魔数，再以 `-nostdin -protocol_whitelist file` 和显式图片解复用器调用，仅允许本地图片输入。 |

> **Linux 说明**　Linux 上无 macOS `sips`，`cwebp` 可直出 PNG/JPEG/WebP，具备 WebP 编码能力的 `ffmpeg` 可补充处理 GIF/BMP/TIFF。HEIC/HEIF 在缺少 `sips` 时会安全返回 `reason: "unsupported_format"`，绝不修改原图。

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

`install.sh` 会检测 Python 3.9+ 与 `PATH`，不覆盖已有文件/链接，并支持 `--dry-run`、`--uninstall` 与可选 `--init codex|claude|agy|all`。

3. **启用 Hooks** — 可使用内置命令预览并幂等合并（自动创建 `.bak.*` 备份，不覆盖已有用户配置）：

```bash
imgskim --init all --dry-run
imgskim --init all
# 如需仅卸载 imgskim 管理的 Hook：
imgskim --uninstall all --dry-run
```

或手动将 [`examples/`](./examples/) 中对应的配置片段合并到本机配置（将其中的 `/path/to/imgskim` 替换为实际路径）：

- **Codex**：`~/.codex/hooks.json` ← [`examples/codex-hooks.json`](./examples/codex-hooks.json)
- **Claude Code**：`~/.claude/settings.json` ← [`examples/claude-settings-hooks.json`](./examples/claude-settings-hooks.json)
- **Antigravity**：`~/.gemini/config/hooks.json` ← [`examples/agy-hooks.json`](./examples/agy-hooks.json)
- **Chrome DevTools MCP**（推荐搭配使用）：[`examples/chrome-devtools-mcp.json`](./examples/chrome-devtools-mcp.json)

4. **环境自检：**

```bash
imgskim --doctor
```

## CLI 常用用法

```bash
# 单文件压缩（stdout 输出路径，--json 输出结构化结果，保持完全兼容）
imgskim screenshot.png
imgskim screenshot.png --json

# 批量文件/目录、dry-run 预览与安全输出目录
imgskim ./screenshots --recursive --dry-run --json
imgskim ./screenshots --output-dir ./slim-out

# 诊断与缓存管理
imgskim --doctor --json
imgskim --cache-status
imgskim --cache-clean --all --dry-run  # 只预览文件数量和可释放字节数
imgskim --cache-clean          # 仅清理过期的受管缓存文件
imgskim --cache-clean --all    # 清理全部受管的 skim-/mcp- 缓存文件

# 可选本地聚合节省统计（默认关闭；不记录路径、图像，无任何外传）
IMGSKIM_STATS=1 imgskim screenshot.png
imgskim --stats
imgskim --reset-stats --dry-run  # 只检查是否有可重置的统计文件
imgskim --reset-stats
```

### 何时保留原图

CLI 和三端 Hook 只采用实际文件体积比原图**至少减少 5%** 的副本。缩放和命中缓存时也按同一标准判断。原图为 1000 字节时，950 字节的副本可用，951 字节的副本会被拒绝。

候选均未达标时，CLI 返回原路径、原始尺寸和字节数，JSON 中为 `changed=false`、`reason=no_gain`。即使指定 `--output-dir` 也不会输出副本，此时原图长边可能超过目标值。Hook 保留原路径或内联图片，MCP 的 `offload` 模式仍会保存原图。

### 普通 PNG 自适应 WebP 无损回退（生图 PNG 除外）

首次编码沿用普通档（1280px、q78）或细节档（2048px、q85），也会采用用户指定的尺寸和质量。只有 PNG 首次节省不足 5% 且可用 `cwebp` 时，才从原始 PNG 以 `-z 7` 重试一次。两次编码共用超时预算和缩放策略。无损编码保留的是**缩放后的像素**。使用 `--no-resize` 或 MCP computer-use 时，两次都保持原始尺寸和坐标。重试失败、超时或仍未达标时保留原图。

以下为[仓库合成样本](tests/png_samples.py)在 macOS 和 `cwebp 1.6.0` 下的实测结果，均从 2560×1440 缩至 2048×1152。耗时取七次未命中缓存的编码中位数，排除生成样本的时间。

| 样本 | 原始 PNG | 首次编码（q85） | 最终 WebP | 首次 / 总耗时 |
| --- | ---: | ---: | ---: | ---: |
| 九宫格图表 | 134.8 KiB | 202.5 KiB | 93.8 KiB（−30.5%） | 104 / 221 ms |
| 代码截图 | 152.7 KiB | 112.0 KiB | 112.0 KiB（−26.6%） | 90 / 90 ms |

[工单 #3](https://github.com/HeZai/imgskim/issues/3) 使用的另一张图表为 143.9 → 203.9 → 98.5 KiB，两次编码合计约 225 ms。具体结果随图片、编码器版本和机器而异。

## 配置与旁路

- **单文件跳过压缩**：文件名（含软链接目标）包含 `.orig.`（如 `frame.orig.png`）即可原图直出。
- **临时全局旁路**：设置 `IMGSKIM_BYPASS=1`。
- **细节保留档（`2048px, q85`）**：按词边界匹配 `contact, sheet, grid, sprite, review, delivery, compare, diff`（`preview.png` 不会误匹配 `review`）。

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `IMGSKIM_MAX_EDGE` / `IMGSKIM_QUALITY` | `1280` / `78` | 普通档最大长边（`1..65536`）与编码质量（`0..100`） |
| `IMGSKIM_DETAIL_MAX_EDGE` / `IMGSKIM_DETAIL_QUALITY` | `2048` / `85` | 细节/拼图档最大长边与编码质量 |
| `IMGSKIM_DETAIL_KEYWORDS` | *(默认列表)* | 覆盖细节档关键词（逗号分隔） |
| `IMGSKIM_AGY_MEDIUM_KEYWORDS` | *(默认列表)* | 独立覆盖 AGY `medium` 档关键词 |
| `IMGSKIM_EXTRA_KEYWORDS` | *(空)* | 逗号分隔的额外细节关键词（同时作用于细节档与 AGY `medium`） |
| `IMGSKIM_BYPASS` | `0` | 设为 `1` 时临时旁路 CLI 与 Hook 压缩 |
| `IMGSKIM_MCP_MODE` | `shrink` | 设为 `offload` 时将每张 MCP 图片落盘到私有文件（`0600`） |
| `IMGSKIM_MCP_MIN_B64` | `180000` | MCP 图片触发压缩的最小 Base64 长度 |
| `IMGSKIM_MCP_CONCURRENCY` | `4` | MCP 多图有界并发数（`1..8`） |
| `IMGSKIM_FULLPAGE_ACTION` | `block` | 设为 `warn` 时对内联 `fullPage` 仅提醒不拦截 |
| `IMGSKIM_BIN` | *(进程内复用)* | 显式指定外部 `imgskim` 可执行文件以覆盖默认进程内复用 |
| `IMGSKIM_DEBUG` | `0` | 设为 `1`（或传 `--debug`）向 `stderr` 输出脱敏诊断日志 |
| `IMGSKIM_STATS` | `0` | 设为 `1` 时开启本地聚合节省统计（默认不采集） |

### 旧环境变量迁移（保持向后兼容）

以下旧变量仍完全兼容，并在 `imgskim --doctor` 中给出迁移提示：

| 旧环境变量 | 新环境变量 |
| :--- | :--- |
| `CLAUDE_MCP_IMG_MIN_B64` | `IMGSKIM_MCP_MIN_B64` |
| `CLAUDE_MCP_IMG_MODE` | `IMGSKIM_MCP_MODE` |
| `AGENT_FULLPAGE_ACTION` | `IMGSKIM_FULLPAGE_ACTION` |

## 缓存清理

Codex 和 AGY 的生图预览按源文件内容摘要和编码方式复用。即使替换图片时保留了路径、文件大小和修改时间，新内容也会生成独立副本。若使用 `IMGSKIM_BIN` 处理生图 JPEG，请同步升级外部 imgskim。普通 CLI 文件仍按路径、修改时间、大小和编码参数复用缓存。

默认情况下，Claude Code 的 `Read` 和 MCP `shrink` 按已授权响应的图片内容和编码参数复用合格副本。内联原图只写入临时目录，私有缓存中的副本可跨会话保留至清理时。显式指定 `IMGSKIM_BIN` 时内联缓存仅本次有效，MCP `offload` 仅保留最终落盘文件。

**自动清理默认关闭。** 默认情况下，缓存保存在当前用户的私有缓存根目录（优先 `XDG_CACHE_HOME`、`~/Library/Caches` 或 `~/.cache`，不可用时回退系统临时目录）下的 `imgskim-<UID>/`，目录权限 `0700`、文件权限 `0600`（非 POSIX 环境自动安全降级）。可通过 `IMGSKIM_CACHE_DIR` 指定自定义父目录。

| 环境变量 | 默认值 | 作用 |
| :--- | :--- | :--- |
| `IMGSKIM_CACHE_CLEANUP` | `0` | 设为 `1` 启用自动清理 |
| `IMGSKIM_CACHE_TTL_HOURS` | `24` | 保留小时数（整数 `1..87600`）。无效值会停止自动清理，手动清理时报错，可用 `--ttl-hours` 显式覆盖。 |
| `IMGSKIM_CACHE_SCAN_LIMIT` | `256` | 单次自动清理对受管文件执行 `stat()` 检查的上限（通过游标跨次续扫） |
| `IMGSKIM_CACHE_DIR` | 用户私有缓存根目录 | 自定义缓存父目录，实际目录为其下的 `imgskim-<UID>/` |

自动清理每次最多对 `IMGSKIM_CACHE_SCAN_LIMIT` 个 `skim-` / `mcp-` 受管文件执行 `stat()` 检查、删除最多 50 个过期受管普通文件，并通过游标保证大目录下后续调用持续推进（按偏移续扫时仍会通过 `os.scandir` 跳过前缀目录项，但不对其调用 `stat()`）；MCP 多图落盘每批只清理一次。绝不触碰原图、无关文件、符号链接与子目录。

## 本地开发、代码检查与 Pre-commit

```bash
# 运行完整单测与三端契约测试
python3 -m unittest discover -s tests -v

# 运行 Ruff 检查与格式校验（pyproject.toml 已适配无后缀的 bin/imgskim）
ruff check . bin/imgskim
ruff format --check . bin/imgskim

# 可选：启用本地 pre-commit 钩子
pre-commit install
```

发布流程与建议的 `main` 分支保护规则请参见 [docs/RELEASING.md](./docs/RELEASING.md)。

## 开源协议

[MIT](./LICENSE)

<h1 align="center">
  <img src="./docs/assets/imgskim.png" width="544" alt="imgskim 为编程助手提供更小的图片。Retina PNG 样本从 5,177 KiB 降至 508 KiB。">
</h1>

[English](./README.md) · 简体中文 | [快速开始](#快速开始) · [安装 Hook](#安装-hook) · [压缩实测](#本地实测压缩数据) · [CLI](#cli-常用用法)

**imgskim** 在本地为 **Codex** 和 **Claude Code** 生成轻量图片副本，保留原图。它还可以压缩 Claude Code 收到的 MCP 截图，为 **Antigravity** 设置默认读图分辨率。

## 快速开始

用上面的封面试一次压缩，无需安装 Hook。准备好 Python 3.9+ 和图片编码器即可，无需安装第三方 Python 包。推荐使用 `cwebp` 生成 WebP，macOS 可运行 `brew install webp`，Debian 或 Ubuntu 可运行 `sudo apt install webp`。

```bash
git clone https://github.com/HeZai/imgskim.git
cd imgskim
./bin/imgskim docs/assets/imgskim.png --json
```

Windows 用户将最后一条命令换成 `py -3 bin/imgskim docs/assets/imgskim.png --json`。

对比输出中的 `orig_bytes` 和 `new_bytes`。在 macOS 上用 `cwebp 1.6.0` 实测，封面从 **608.1 KiB 降至 32.9 KiB**，尺寸保持 1280×640。`changed` 为 `true` 时，`path` 指向缓存副本。封面上标注的 [Retina 压测数据](#本地实测压缩数据) 来自另一张图片。

## 安装 Hook

在 macOS 或 Linux 上进入仓库，先预览单个客户端的配置变更，再安装 CLI 和对应的 Hook。按需将 `codex` 换成 `claude`、`agy` 或 `all`。

```bash
./scripts/install.sh --init codex --dry-run
./scripts/install.sh --init codex
```

- **只安装 CLI** 可运行 `./scripts/install.sh`。如果找不到命令，将 `~/.local/bin` 加入 `PATH`。
- **添加其他客户端** 可先运行 `imgskim --init claude --dry-run` 预览，确认后去掉 `--dry-run` 执行。
- **移除 Hook** 可先运行 `imgskim --uninstall codex --dry-run` 预览，去掉 `--dry-run` 后只移除 Codex 的受管 Hook，保留 CLI。

`install.sh` 会检测 Python 3.9+ 与 `PATH`，不覆盖已有文件/链接，并支持 `--dry-run`、`--uninstall` 与可选 `--init codex|claude|agy|all`。

安装脚本的 `--uninstall --init all` 会同时移除本仓库的 CLI 链接与受管 Hook。两种方向都可在 `--init 目标` 前后加 `--dry-run`，仅展示计划，不建目录、改权限、改链接、配置或备份。目标缺失、为空、未知或被选项占用时先报错。

CLI 的 `--home-dir DIR` 指定客户端配置主目录，适用于初始化、卸载和按端自检。省略时用当前用户主目录，显式空值会被拒绝。所有目标先检查配置结构、路径及可判定的写入冲突。配置有重复键或无效的 JSON 值时停止。保留已有空组、包装命令、其他仓库的命令和自定义的超时或提示文字。初始化预览列出拟新增、更新和保留的脚本，卸载预览给出拟移除数量。相同脚本的包装命令和过短的 timeout 请手动核对，工具不会执行配置命令或自动调整超时。图像转码示例给 20 秒，轻量保护给 5 秒。

每份配置独立原子替换，旧配置先备份到同目录的 `.bak.*`（0600）。卸载时参考最近一次备份辨认原有空对象和空事件列表，不从备份恢复命令。中途写入失败时命令列出失败目标、已写入目标及备份，不跨端回滚。确认后可将各备份复制回对应配置。新建的配置没有旧文件备份，可用 `--uninstall` 移除受管规则。

**Windows** 可跳过 Bash 安装脚本。将 Python 3.9+ 加入 `PATH` 后，在仓库根目录运行以下命令。

```powershell
py -3 bin/imgskim --init all --dry-run
py -3 bin/imgskim --init all
py -3 bin/imgskim --uninstall all --dry-run
```

没有 `py` 启动器时，将 `py -3` 换成 `python`。Windows 下生成的 Hook 也按此顺序选择解释器，并为 Codex 设置 `commandWindows`。按端自检用 `legacy` 标记旧安装器生成的 Windows 命令。`--init all --dry-run --json` 在 `update` 中列出将更新的脚本。去掉 `--dry-run` 后只更新受管命令，保留自定义超时、包装命令和参数。

Windows 仓库路径含 `$` 或反引号时，安装程序通过 [Claude Code 的 `args` 字段](https://code.claude.com/docs/en/hooks#exec-form-and-shell-form) 直接传递脚本路径，避免被 Shell 展开。这种情况需要 Claude Code 2.1.139 或更高版本。

手动配置时，将 [`examples/`](./examples/) 中的片段合并到本机配置，把 `/path/to/imgskim` 替换为实际路径。Windows 路径使用正斜杠（如 `C:/My Tools/imgskim`），按本机环境调整 Python 命令。

- **Codex**：`~/.codex/hooks.json` ← [`examples/codex-hooks.json`](./examples/codex-hooks.json)
- **Claude Code**：`~/.claude/settings.json` ← [`examples/claude-settings-hooks.json`](./examples/claude-settings-hooks.json)
- **Antigravity**：`~/.gemini/config/hooks.json` ← [`examples/agy-hooks.json`](./examples/agy-hooks.json)
- **Chrome DevTools MCP**（推荐搭配使用）：[`examples/chrome-devtools-mcp.json`](./examples/chrome-devtools-mcp.json)

### 环境自检

```bash
imgskim --doctor
imgskim --doctor all --json
imgskim --doctor codex --home-dir ./sandbox
```

基础自检看本地脚本、编码器和缓存，不要求安装客户端。指定 `codex`、`claude`、`agy` 或 `all` 会另查配置。未配置、缺项、不可读、结构错误、脚本失效和重复规则返回非零状态。`wrapped` 表示可能经过自定义包装。宿主信任和实际执行显示 `unknown`，不会自动授信。按输出提示在客户端核对 Hook 与实际图片。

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

### 多轮示例（估算）

如果客户端在后续请求中再次携带历史图片，同一张图就会重复占用请求空间。本地缓存命中仅省去重新编码。会话存储、请求内容、服务端提示缓存命中、实际流量和费用都需要分别测量。

假设每轮发一次请求，前 10 轮各引入一张图片，当轮及以后每次都携带已有的全部图片，直至第 30 轮。首次加重放共 **10 + 245 = 255** 次。按上表 Retina 样本的取整读数，1 KiB = 1024 字节，1 MB = 10⁶ 字节。每张图单独编码为 `4 × ceil(字节数 / 3)` 个 Base64 字符（ASCII）。

| 单图 | 二进制字节 | Base64 字符 | 二进制合计 MB | Base64 合计 MB |
| ---: | ---: | ---: | ---: | ---: |
| 5,177 KiB | 5,301,248 | 7,068,332 | 1,351.8 | 1,802.4 |
| 508 KiB | 520,192 | 693,592 | 132.6 | 176.9 |

估算二进制降幅 **90.2%**。如果十个独立会话各带一张图且仅出现一次，合计为 53.0 → 5.2 MB，Base64 为 70.7 → 6.9 MB。以上未计封装、传输压缩、重试及客户端再处理。云端流量、计费和提示缓存命中未知。Codex 内置生图首次返回不经过本项目的 `view_image` Hook。参见[三端回归记录](docs/regression-16.md)。

## 包含组件与各 Agent Hook 支持范围

不同 Agent 上游协议支持的 Hook 能力不同，`imgskim` 仅在上游协议明确支持的范围内对齐：

| 组件 | 适用端与协议范围 | 作用 |
| :--- | :--- | :--- |
| `bin/imgskim` | 共享核心 CLI（`lib/imgskim_core.py`） | 支持单文件与批量/目录压缩、`--dry-run`、安全 `--output-dir`、`--doctor`、`--cache-status`/`--cache-clean`、`--stats` 及 `--init`/`--uninstall`，原图零改动。 |
| `hooks/codex/shrink_view_image.py` | Codex `PreToolUse`（`view_image`） | 仅对 `cwd` 内的规范化普通本地图片转码，合法改写保持 `permissionDecision: "allow"` 与 `updatedInput` 配对；远程 URL、`review_only`、越界或软链接越界、无法判定 `cwd` 时直接放行交由原工具授权。 |
| `hooks/claude/shrink_read_image.py` | Claude Code `PostToolUse`（`Read`） | 只压缩 `Read` 已获准返回的图片，不重新读取磁盘原文件；先校验 MIME，对含可信尺寸的小 JPEG/WebP 快速跳过。 |
| `hooks/claude/shrink_mcp_image.py` | Claude Code `PostToolUse`（MCP） | 通过 `updatedToolOutput` 压缩 MCP 返回的 Base64 图片，多图支持有界并发（保序、共享总预算、单图失败回退）；`computer` 类工具自动 `--no-resize` 保持点击坐标不变。 |
| `hooks/shared/guard_fullpage.py` | Codex & Claude `PreToolUse` | 阻止（或提醒）未传落盘路径（`filePath`/`filename`）的内联 `fullPage` 整页截图。 |
| `hooks/agy/image_guard.py` | Antigravity `PreToolUse`（`read_file`/`view_file`） | 尊重 `ImageOptions.MediaResolution` 和旧版顶层 `MediaResolution`。两处都缺失、为 `null` 或空白时才设为 `low`（命中细节关键词设为 `medium`），保留其余 `ImageOptions` 字段、`.orig.` 与软链接规则。（AGY 不支持 PostToolUse 图片内容改写。） |

## 编码器支持与 Linux 回退说明

| 编码器 | 输出格式 | 直接支持的输入格式 | 说明 |
| :--- | :--- | :--- | :--- |
| `cwebp`（推荐） | `.webp` | PNG、JPEG、WebP、TIFF（取决于构建） | 可通过 `brew install webp` 或 `apt install webp` 安装。若构建不支持 TIFF，macOS 会先用 `sips` 解码。 |
| `sips`（macOS 原生） | `.jpg`（或供 `cwebp` 预解码为 PNG） | PNG、JPEG、WebP、GIF、BMP、TIFF、HEIC、HEIF | 缺少 `cwebp` 时，仅将确认不含透明通道的图片转为 JPEG。否则对下列支持的格式尝试用 FFmpeg 的 `libwebp` 编码，失败时保留原图。 |
| `ffmpeg`（Linux/macOS 回退） | `.webp` | PNG、JPEG、WebP、GIF、BMP、TIFF | 先校验图片头魔数，再以 `-nostdin -protocol_whitelist file` 和显式图片解复用器调用，仅允许本地图片输入。 |

选择 FFmpeg 时，`--dry-run` 和实际编码使用与 `--doctor` 相同的 WebP 试编码检查。若构建缺少 `libwebp`，且 `sips` 无法确认图片不含透明通道，保留原图并返回 `transparency`。只有 FFmpeg 可选时返回 `no_encoder`。已有合格缓存副本仍可复用。

> **Linux 说明**　Linux 上无 macOS `sips`，`cwebp` 可直出 PNG/JPEG/WebP，具备 WebP 编码能力的 `ffmpeg` 可补充处理 GIF/BMP/TIFF。HEIC/HEIF 在缺少 `sips` 时会安全返回 `reason: "unsupported_format"`，绝不修改原图。

## CLI 常用用法

```bash
# 单文件压缩（stdout 输出路径，--json 输出结构化结果，保持完全兼容）
imgskim screenshot.png
imgskim screenshot.png --json

# 批量文件/目录、dry-run 预览与安全输出目录
imgskim ./screenshots --recursive --dry-run --json
imgskim ./screenshots --recursive --jobs 4 --json
imgskim ./screenshots --output-dir ./slim-out

# 先预览，再反复导出到输入目录下的子目录
imgskim ./screenshots -r --output-dir ./screenshots/slim --dry-run --json
imgskim ./screenshots -r --output-dir ./screenshots/slim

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

使用 `--recursive` 时，扫描每个输入目录都会跳过其中的 `--output-dir` 及其全部子目录。命令行单独列出的文件仍会处理，包括输出目录中的文件。如果输出目录与任一递归输入目录相同，imgskim 会在写入前以状态码 2 退出。`--dry-run` 使用相同的选图和校验规则。

`--jobs` 可选 1 到 4，默认 1。批量写入私有缓存时可并行处理，结果按输入顺序返回。单文件、`--dry-run` 和 `--output-dir` 始终串行。同一批次中，缓存键相同的任务会等待前一项发布或撤回副本后再查缓存。MCP 并发数单独配置。

比较并发效果时，在同一台机器上固定输入目录和编码器，分别用 `--jobs 1` 和 `--jobs 4` 测量。冷缓存每次指定新的空 `IMGSKIM_CACHE_DIR`，热缓存先跑一次再复用同一目录。各测 7 次取中位数，同时核对输出顺序、尺寸和副本内容。命中缓存较多时串行可能更快。

### 何时保留原图

CLI、Codex 和 Claude Code 只采用实际文件体积比原图**至少减少 5%** 的副本。缩放和命中缓存时也按同一标准判断。原图为 1000 字节时，950 字节的副本可用，951 字节的副本会被拒绝。

候选均未达标时，CLI 返回原路径、原始尺寸和字节数，JSON 中为 `changed=false`、`reason=no_gain`。即使指定 `--output-dir` 也不会输出副本，此时原图长边可能超过目标值。Hook 保留原路径或内联图片，MCP 的 `offload` 模式仍会保存原图。

CLI 和 Codex 支持通过带图片扩展名的软链接（如 `screen.png`）显式读取无扩展名的目标。目录扫描仍跳过软链接。指定 `IMGSKIM_BIN` 时，Codex 会把已校验的真实路径传给外部程序，并通过 `_IMGSKIM_EXTENSION_HINT` 传递图片后缀。本版 CLI 支持该提示。

Codex 只处理工作目录内的目标。Windows 上，Codex 和 AGY 支持本地扩展盘符路径（如 `\\?\C:\repo\screen.png`），会在解析路径前跳过 UNC 路径（包括 `\\?\UNC\`）和 URI。

对支持的扩展名，按文件头识别的格式选择编码器和判断是否跳过小图。JPEG、PNG、WebP 和 TIFF 的 EXIF 方向为 2–8、非法或无法确认时保留原图（`exif_orientation`），无标记或方向 1 可正常转码。遇到多帧 GIF、APNG、动画 WebP、多页 TIFF 或控制信息不完整时保留原图（`animated` 或 `invalid_animation`）。这些检查先于缓存复用。`--no-resize` 和 MCP computer 保持像素尺寸和画面朝向，不保证逐像素无损，也无法控制宿主后续如何显示图片。

HEIC/HEIF 中的图片序列、非零旋转或镜像标记会触发原图保护。`sips` 解码生成的中间 PNG 也会检查方向和动画。使用 FFmpeg 编码时，带 `tRNS` 透明色的 1、2、4 位灰度 PNG 会保留原图，原因标记为 `transparency`。

Claude Read 根据实际载荷大小和图片头中的像素尺寸快速跳过小型 JPEG/WebP。若从文件头前 768 字节无法确定尺寸，则进入完整处理流程。

### PNG 自适应 WebP 无损回退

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
| `IMGSKIM_MCP_MODE` | `shrink` | 设为 `offload` 时将每张内联 MCP 图片落盘到私有文件（`0600`） |
| `IMGSKIM_MCP_MIN_B64` | `180000` | 单图 Base64 字符数达到下限即参与压缩判断，JPEG 和 WebP 不再另设字节下限。仍须节省至少 5%，不影响落盘 |
| `IMGSKIM_MCP_LEGACY_OUTPUT` | `0` | 旧版 Claude Code（如 2.1.120）可设为 `1`，让 MCP Hook 只返回 [`updatedMCPToolOutput`](https://code.claude.com/docs/en/hooks#posttooluse-decision-control)。不改变 Read |
| `IMGSKIM_MCP_CONCURRENCY` | `4` | MCP 多图有界并发数（`1..8`） |
| `IMGSKIM_FULLPAGE_ACTION` | `block` | 设为 `warn` 时对内联 `fullPage` 仅提醒不拦截 |
| `IMGSKIM_BIN` | *(进程内复用)* | 显式指定外部 `imgskim` 可执行文件以覆盖默认进程内复用 |
| `IMGSKIM_DEBUG` | `0` | 设为 `1`（或传 `--debug`）向 `stderr` 输出脱敏诊断日志 |
| `IMGSKIM_STATS` | `0` | 设为 `1` 时开启本地聚合节省统计（默认不采集） |
| `IMGSKIM_STATS_DIR` | 私有缓存目录 | 直接指定统计目录，使用其下的 `stats.json` 和 `.stats.lock` |

统计只在开启后本地累计，更新与重置使用同一把锁。CLI 批量处理结束时合并写入一次，仍按每张输入图片计数。仅接受完整、有效的原有聚合格式。遇到同名异构文件、链接或不安全目录时保留原文件、提示冲突，可改用独立私有目录。`--stats` 和 `--reset-stats` 发生冲突时返回非零状态。统计不保存路径、图片或云端费用。调试默认关闭，仅向 stderr 写事件、原因、路径短摘要等，不打印文件名、URI 或异常 MIME 内容。

两种模式均不下载远端图片。`shrink` 原样保留 URL 和文件 ID。`offload` 只透传明确的 HTTP(S) 引用和正常文件 ID，将 `source.url` 中的 `data:image/…;base64,…` 作为内联图片落盘。引用字段冲突、文件 ID 夹带 data URL、解析或写入失败时仅返回脱敏提示。无源路径的 MCP 内联图片使用普通档，临时目录名不会触发细节档。

`shrink` 和 `offload` 都在判断压缩阈值和严格解码前移除 Base64 载荷中的 ASCII 空白，可接受按 76 列换行的内容。其他非法字符仍会导致解码失败。

在同一次 `shrink` 响应中，移除空白后 Base64 内容相同、MIME 一致（忽略大小写）的图片共用一次转码。例如四张相同的截图仍返回四个图块，保留各自的顺序和标注，统计按最终采用的四个位置计算。复用只减少重复计算，失败时各自保留原块。`offload` 仍为每个位置单独保存文件。

MCP 原生图片无论直接放在列表中，还是放在对象的 `content` 中，都会按原顺序保留同批的 `audio`、`resource` 和 `resource_link`。混合响应中出现未知块类型时，`shrink` 放弃整批改写，`offload` 将未知块替换为文字提示并继续逐张保存。

`shrink` 保留异常图片块。`offload` 在旁路、低于下限或没有合格副本时保存原始响应字节，未知 MIME 使用 `.bin`。缺少数据、Base64 无效或落盘失败时只返回错误文字。

指定 `IMGSKIM_BIN` 时，Hook 仍需在本机解码验证副本。请确保 Hook 能找到 `cwebp`、`ffmpeg`、`sips` 或仅适用于 WebP 的 `dwebp`。缺少解码器时保留原图，可用 `--doctor` 检查，或开启 `IMGSKIM_DEBUG=1` 查看 `decoder_unavailable`。对非 JPEG 原图，只有 `sips` 能确认原图没有透明通道时才接受外部程序返回的 JPEG。没有 `sips` 时保留原图。

### 旧环境变量迁移（保持向后兼容）

以下旧变量仍完全兼容，并在 `imgskim --doctor` 中给出迁移提示：

| 旧环境变量 | 新环境变量 |
| :--- | :--- |
| `CLAUDE_MCP_IMG_MIN_B64` | `IMGSKIM_MCP_MIN_B64` |
| `CLAUDE_MCP_IMG_MODE` | `IMGSKIM_MCP_MODE` |
| `AGENT_FULLPAGE_ACTION` | `IMGSKIM_FULLPAGE_ACTION` |

## 缓存清理

CLI 和 Codex 按路径、内容摘要、尺寸、质量、缩放策略和编码器区分缓存。即使时间和大小不变，换图也会重新处理。读图期间发现源文件变化时保留原路径。新副本与命中副本均核验格式、实际解码、目标尺寸和收益。损坏时在原预算内尝试重建，失败则保留输入。

私有缓存中的 `.verified-v1` 最多保存 4,096 条校验记录。CLI 批量处理时共享一份索引快照，在批次结束后合并新增记录。每条记录仅保存缓存文件名、副本内容、格式、解码器及其文件版本和校验策略的联合摘要。更换解码器后会重新解码。命中时仍核验副本字节、格式、方向、尺寸及体积，完全匹配才复用上次解码结论。缺少记录或索引不可用时重新解码。外部 CLI 返回的副本始终重新解码。

默认情况下，Claude Code 的 `Read` 和 MCP `shrink` 按已授权响应的图片内容和编码参数复用合格副本。内联原图只写入临时目录，私有缓存中的副本可跨会话保留至清理时。显式指定 `IMGSKIM_BIN` 时内联缓存仅本次有效，MCP `offload` 仅保留最终落盘文件。

**自动清理默认关闭。** 默认情况下，缓存保存在当前用户的私有缓存根目录（优先 `XDG_CACHE_HOME`、`~/Library/Caches` 或 `~/.cache`，不可用时回退系统临时目录）下的 `imgskim-<UID>/`，目录权限 `0700`、文件权限 `0600`（非 POSIX 环境自动安全降级）。可通过 `IMGSKIM_CACHE_DIR` 指定自定义父目录。

默认根不可创建、不可写或不安全时，使用系统临时根下同名私有目录。显式指定的缓存根无效，或受管子目录为链接、属主或权限不安全时停止使用该缓存。内联压缩仍可使用本次的私有临时目录，`offload` 持久落盘失败只返回文字。状态、自检与预览不会为探测创建目录。

| 环境变量 | 默认值 | 作用 |
| :--- | :--- | :--- |
| `IMGSKIM_CACHE_CLEANUP` | `0` | 设为 `1` 启用自动清理 |
| `IMGSKIM_CACHE_TTL_HOURS` | `24` | 保留小时数（整数 `1..87600`）。无效值会停止自动清理，手动清理时报错，可用 `--ttl-hours` 显式覆盖。 |
| `IMGSKIM_CACHE_SCAN_LIMIT` | `256` | 单次自动清理对受管文件执行 `stat()` 检查的上限（通过游标跨次续扫） |
| `IMGSKIM_CACHE_DIR` | 用户私有缓存根目录 | 自定义缓存父目录，实际目录为其下的 `imgskim-<UID>/` |

自动清理每次最多对 `IMGSKIM_CACHE_SCAN_LIMIT` 个 `skim-` / `mcp-` 受管文件执行 `stat()` 检查、删除最多 50 个过期受管普通文件，并通过游标保证大目录下后续调用持续推进（按偏移续扫时仍会通过 `os.scandir` 跳过前缀目录项，但不对其调用 `stat()`）；MCP 多图落盘每批只清理一次。绝不触碰原图、无关文件、符号链接与子目录。

批次中首张实际进入缓存处理的图片触发清理，保护整批输入及别名。手动清理返回已删除、剩余和处理失败的数量。并发消失不计为删除或失败，检查、删除或游标写入失败时返回非零状态。无法确认的剩余数在 JSON 中为 `null`，预览不改文件与游标。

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

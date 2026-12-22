# imgskim

English | [简体中文](./README.zh-CN.md)

**Stop coding agents from replaying multi-megabyte PNGs on every turn.**

Prompt Caching saves token cost, not upload bandwidth. Under stateless HTTP replay, inline Base64 screenshots are re-uploaded on every turn — and because images are byte-heavy but token-light, auto-compaction often never triggers before your traffic or request size blows up.

`imgskim` is a zero-dependency Python 3.9+ CLI and hook pack for **Codex**, **Claude Code**, and **Antigravity (AGY)**. It transparently serves lightweight WebP copies to agents without ever modifying your original files.

## Local Benchmarks

Measured locally on macOS (`cwebp 1.6.0`, minimal desktop `PATH`):

| Sample | Mode / Tier | Resolution | Before → After | Reduction |
| :--- | :--- | :--- | :--- | :---: |
| Real 720p PNG | Normal (`1280px, q78`) | `1280×720 → 1280×720` | `1,229 KiB → 43 KiB` | **-96.5% (28.4×)** |
| Real HD PNG | Normal (`1280px, q78`) | `1376×768 → 1280×715` | `2,094 KiB → 173 KiB` | **-91.7% (12.1×)** |
| Real Contact Sheet PNG | Detail (`2048px, q85`) | `1952×728 → 1952×728` | `3,041 KiB → 230 KiB` | **-92.4% (13.2×)** |
| High-Entropy Retina PNG (stress test) | Normal (`1280px, q78`) | `3024×1964 → 1280×832` | `5,177 KiB → 508 KiB` | **-90.2% (10.2×)** |
| Claude MCP `take_screenshot` (Base64) | PostToolUse (`shrink`) | `1376×768 → 1280×715` | `2,791 KiB → 231 KiB` | **-91.7%** |
| Claude MCP `computer-use` (Base64) | PostToolUse (`--no-resize`) | `1376×768 → 1376×768` | `2,791 KiB → 309 KiB` | **-88.9% (coords kept)** |

> **Multi-turn impact (30 turns, 10 images = 255 stateless replays):** raw Retina PNGs `~1.0 GB` → `1280px` WebP `~40 MB` (**-96%**) → combined with subagent isolation `~4.8 MB` (**212× less**).

## What's Included

| Component | Target | What It Does |
| :--- | :--- | :--- |
| `bin/imgskim` | Shared CLI | Converts images to cached WebP (`cwebp`, falling back to macOS `sips` JPEG or `ffmpeg` WebP). Never edits originals; auto-cleans temp cache after 24h. |
| `hooks/codex/shrink_view_image.py` | Codex `PreToolUse` | Rewrites `view_image` path to a slim WebP copy. |
| `hooks/claude/shrink_read_image.py` | Claude Code `PreToolUse` | Rewrites `Read` on large images to a slim WebP copy (zero overhead on non-image files). |
| `hooks/claude/shrink_mcp_image.py` | Claude Code `PostToolUse` | Compresses large Base64 MCP images via `updatedToolOutput`. Automatically uses `--no-resize` for `computer` tools to preserve click coordinates. |
| `hooks/shared/guard_fullpage.py` | Codex & Claude `PreToolUse` | Blocks inline `fullPage` screenshots unless a disk path (`filePath`/`filename`) is passed. |
| `hooks/agy/image_guard.py` | Antigravity `PreToolUse` | Sets `ImageOptions.MediaResolution` to `low` (or `medium` on detail keywords) when omitted; always respects explicit `medium`/`high`. |

## Quick Start

1. **Install `cwebp` (recommended for WebP):**

```bash
# macOS
brew install webp

# Debian / Ubuntu
sudo apt install webp
```

2. **Clone and link the CLI:**

```bash
git clone https://github.com/HeZai/imgskim.git ~/app/imgskim
~/app/imgskim/scripts/install.sh
```

3. **Enable hooks** by merging the snippets in [`examples/`](./examples/) into your agent configs (replace `/path/to/imgskim` with your actual clone path):

- **Codex**: `~/.codex/hooks.json` ← [`examples/codex-hooks.json`](./examples/codex-hooks.json)
- **Claude Code**: `~/.claude/settings.json` ← [`examples/claude-settings-hooks.json`](./examples/claude-settings-hooks.json)
- **Antigravity**: `~/.gemini/config/hooks.json` ← [`examples/agy-hooks.json`](./examples/agy-hooks.json)
- **Chrome DevTools MCP** (recommended alongside hooks): see [`examples/chrome-devtools-mcp.json`](./examples/chrome-devtools-mcp.json) to capture `1280×720` WebP at the source.

Restart your agent session to pick up the new hooks.

## Configuration & Bypass

- **Bypass compression for a file:** include `.orig.` in the filename (e.g. `frame.orig.png`).
- **Detail-preserving tier (`2048px, q85`):** automatically applied when the path matches `contact, sheet, grid, sprite, review, delivery, compare, diff`.
- **Useful environment variables:**

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `IMGSKIM_MAX_EDGE` / `IMGSKIM_QUALITY` | `1280` / `78` | Normal tier max edge & quality |
| `IMGSKIM_DETAIL_MAX_EDGE` / `IMGSKIM_DETAIL_QUALITY` | `2048` / `85` | Detail/contact-sheet tier limits |
| `IMGSKIM_EXTRA_KEYWORDS` | *(empty)* | Comma-separated extra path keywords for detail tier & AGY `medium` |
| `IMGSKIM_MCP_MODE` | `shrink` | Set `offload` to drop MCP Base64 inline images and return disk paths only |
| `IMGSKIM_FULLPAGE_ACTION` | `block` | Set `warn` to allow inline `fullPage` captures with a hint instead of blocking |

## License

[MIT](./LICENSE)

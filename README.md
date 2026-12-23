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

## What's Included & Agent Hook Scope

Each agent supports a different upstream hook protocol. `imgskim` aligns strictly with what each agent's protocol supports:

| Component | Target & Upstream Hook Scope | What It Does |
| :--- | :--- | :--- |
| `bin/imgskim` | Shared CLI (`lib/imgskim_core.py`) | Compresses single files or batches/directories into private copies (or `--output-dir`), with `--dry-run`, `--doctor`, `--cache-status`, `--cache-clean`, `--stats`, and `--init`/`--uninstall`. Originals stay intact. |
| `hooks/codex/shrink_view_image.py` | Codex `PostToolUse` (`image_genimagegen`) and `PreToolUse` (`view_image`) | Caches previews after generation and edits. Rewrites reads of local files inside `cwd` and images generated in the current session, pairing `permissionDecision: "allow"` with `updatedInput`. Skips remote targets, `review_only`, symlink escapes and unknown working directories. |
| `hooks/claude/shrink_read_image.py` | Claude Code `PostToolUse` (`Read`) | Compresses image data returned by an authorized `Read` without re-reading user files from disk. Checks MIME first and fast-skips small JPEG/WebP with trusted dimensions. |
| `hooks/claude/shrink_mcp_image.py` | Claude Code `PostToolUse` (MCP) | Compresses Base64 MCP images via `updatedToolOutput` with bounded multi-image concurrency (preserving order & shared deadline). Uses `--no-resize` for `computer` tools to preserve click coordinates. |
| `hooks/shared/guard_fullpage.py` | Codex & Claude `PreToolUse` | Blocks (or warns on) inline `fullPage` screenshots unless a disk path (`filePath`/`filename`) is passed. |
| `hooks/agy/image_guard.py` | Antigravity `PostToolUse` (`generate_image`) and `PreToolUse` (`read_file`/`view_file`) | Caches generated and edited images for `low` resolution reads. Defaults to `low` or `medium` on detail keywords, preserving explicit resolution and other `ImageOptions`. |

### Built-in image generation, editing and session caching

After upgrading, rerun `imgskim --init codex` and `imgskim --init agy` to add the generation hooks. Review the new commands in Codex with `/hooks`. After each successful generation or edit, imgskim caches a private preview of the saved output. A later read can also build a missing preview. Savings statistics count only previews used for reads.

- **Codex** recognizes `$CODEX_HOME/generated_images/<session_id>/` (under `~/.codex` by default) and `<cwd>/generated_images/`. Editing the most recent image can select the last preview. Generated PNG previews therefore use full-size lossless WebP, including RGB values under transparent pixels. Reads with `detail: "original"` or `"high"` and reads through symlinks or aliases containing `..` keep the original path. Codex also skips files with multiple hard links because a single path cannot identify their origin.
- **AGY** recognizes images in `~/.gemini/antigravity*/brain/<conversation_id>/`, including images the `image-generator` subagent saves in its parent conversation. JPEG previews at `low` can use lossy compression and resizing. Even generated JPEGs of 200,000 bytes or less qualify for encoding. A preview must save at least 5%. Both `medium` and `high` read the original. Use the original saved path for edits. Both agents keep original files and edit references intact.
- **Generated PNGs** must be static and 8-bit. They use `cwebp -z 7 -exact` and a separate cache key. Missing `cwebp`, an external `IMGSKIM_BIN`, a timeout or savings below 5% leave the original path in place.

The [Codex](https://learn.chatgpt.com/docs/hooks#posttooluse) and [AGY](https://antigravity.google/docs/hooks/#posttooluse) hooks preserve the initial inline image. **Savings apply to image bytes on subsequent reads.** imgskim leaves existing conversation history and prompt cache keys untouched. Each provider controls server-side cache hits.

In live sessions, both agents generated an image, viewed it, edited the original and viewed both versions again. The first Codex CLI 0.179.0 PNG went from 3,238,320 to 2,111,804 bytes on read (−34.8%). The first AGY 1.6.2 JPEG read via ACP went from 790,067 to 102,766 bytes (−87.0%). Both sessions reported cached input after editing.

## Encoder Support & Linux Fallback

| Encoder | Output | Directly Supported Input Formats | Notes |
| :--- | :--- | :--- | :--- |
| `cwebp` (recommended) | `.webp` | PNG, JPEG, WebP, TIFF (build-dependent) | Install via `brew install webp` or `apt install webp`. On macOS, `sips` decodes TIFF when `cwebp` lacks TIFF support. |
| `sips` (macOS built-in) | `.jpg` (or PNG pre-decode for `cwebp`) | PNG, JPEG, WebP, GIF, BMP, TIFF, HEIC, HEIF | Automatic macOS fallback when `cwebp` is absent, and pre-decoder for HEIC/GIF/BMP. |
| `ffmpeg` (Linux/macOS fallback) | `.webp` | PNG, JPEG, WebP, GIF, BMP, TIFF | Invoked with `-nostdin -protocol_whitelist file` and explicit image demuxers after magic-byte header validation. |

> **Linux**　`cwebp` handles PNG/JPEG/WebP directly. An `ffmpeg` build with WebP encoding can also handle GIF/BMP/TIFF. HEIC/HEIF on Linux without `sips` safely returns `reason: "unsupported_format"` without touching the original file.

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

`install.sh` checks Python 3.9+ and `PATH`, preserves existing files/symlinks, and supports `--dry-run`, `--uninstall`, and optional `--init codex|claude|agy|all`.

3. **Enable hooks** — either preview and merge automatically (idempotent, creates a `.bak.*` backup, preserves existing user config):

```bash
imgskim --init all --dry-run
imgskim --init all
# To revert only imgskim hooks later:
imgskim --uninstall all --dry-run
```

Or manually merge the snippets in [`examples/`](./examples/) (replace `/path/to/imgskim` with your clone path):

- **Codex**: `~/.codex/hooks.json` ← [`examples/codex-hooks.json`](./examples/codex-hooks.json)
- **Claude Code**: `~/.claude/settings.json` ← [`examples/claude-settings-hooks.json`](./examples/claude-settings-hooks.json)
- **Antigravity**: `~/.gemini/config/hooks.json` ← [`examples/agy-hooks.json`](./examples/agy-hooks.json)
- **Chrome DevTools MCP** (recommended alongside hooks): [`examples/chrome-devtools-mcp.json`](./examples/chrome-devtools-mcp.json)

4. **Verify your environment:**

```bash
imgskim --doctor
```

## CLI Usage

```bash
# Single file (stdout prints output path; --json prints structured JSON)
imgskim screenshot.png
imgskim screenshot.png --json

# Batch files or directories with preview or safe output directory
imgskim ./screenshots --recursive --dry-run --json
imgskim ./screenshots --output-dir ./slim-out

# Diagnostics & cache management
imgskim --doctor --json
imgskim --cache-status
imgskim --cache-clean --all --dry-run
imgskim --cache-clean          # remove expired managed files only
imgskim --cache-clean --all    # remove all managed skim-/mcp- files

# Optional local aggregate savings stats (OFF by default; no paths, no images, no network)
IMGSKIM_STATS=1 imgskim screenshot.png
imgskim --stats
imgskim --reset-stats --dry-run
imgskim --reset-stats
```

### When imgskim keeps the original

The CLI and all three agents use a copy only if its actual file size is **at least 5% smaller** than the original. This includes resized images and cache hits. For a 1,000-byte original, 950 bytes qualifies and 951 bytes does not.

If no candidate meets the threshold, the CLI returns the original path, dimensions, and byte count with `changed=false` and `reason=no_gain`. It publishes no copy, even with `--output-dir`. The original may exceed the target long edge. Hooks leave the path or inline image unchanged. MCP `offload` still saves the original bytes.

### Adaptive lossless WebP for ordinary PNGs (excludes generated previews)

The first pass uses the normal (1280px, q78) or detail (2048px, q85) settings, including any size or quality overrides. Only when a PNG misses the 5% threshold and `cwebp` is available does imgskim retry once with `-z 7`, reading the original PNG again. Both passes share one timeout and the same resize policy. Lossless encoding preserves the **resized pixels**. With `--no-resize` or MCP computer-use, both passes keep the original dimensions and coordinates. If the retry fails, runs out of time, or misses the threshold, imgskim keeps the original.

The [synthetic regression samples](tests/png_samples.py) were measured on macOS with `cwebp 1.6.0` at 2560×1440 → 2048×1152. Times are medians of seven runs without cache hits, excluding image generation.

| Sample | PNG | First pass (q85) | Final WebP | First pass / total time |
| --- | ---: | ---: | ---: | ---: |
| Nine charts | 134.8 KiB | 202.5 KiB | 93.8 KiB (−30.5%) | 104 / 221 ms |
| Code screenshot | 152.7 KiB | 112.0 KiB | 112.0 KiB (−26.6%) | 90 / 90 ms |

The separate [issue #3 reference chart](https://github.com/HeZai/imgskim/issues/3) measured 143.9 → 203.9 → 98.5 KiB in about 225 ms. Results vary by image, encoder build, and machine.

## Configuration & Bypass

- **Per-file bypass:** include `.orig.` in the filename (e.g. `frame.orig.png`), including symlink targets.
- **Temporary global bypass:** set `IMGSKIM_BYPASS=1`.
- **Detail-preserving tier (`2048px, q85`):** matched by word boundaries on `contact, sheet, grid, sprite, review, delivery, compare, diff` (so `preview.png` does **not** falsely match `review`).

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `IMGSKIM_MAX_EDGE` / `IMGSKIM_QUALITY` | `1280` / `78` | Normal tier max edge (`1..65536`) & quality (`0..100`) |
| `IMGSKIM_DETAIL_MAX_EDGE` / `IMGSKIM_DETAIL_QUALITY` | `2048` / `85` | Detail/contact-sheet tier limits |
| `IMGSKIM_DETAIL_KEYWORDS` | *(default list)* | Override detail tier keywords (comma-separated) |
| `IMGSKIM_AGY_MEDIUM_KEYWORDS` | *(default list)* | Independent override for AGY `medium` keywords |
| `IMGSKIM_EXTRA_KEYWORDS` | *(empty)* | Extra keywords added to both detail tier & AGY `medium` |
| `IMGSKIM_BYPASS` | `0` | Set to `1` to temporarily bypass compression across CLI & hooks |
| `IMGSKIM_MCP_MODE` | `shrink` | Set `offload` to save each MCP image to a private file (`0600`) |
| `IMGSKIM_MCP_MIN_B64` | `180000` | Minimum Base64 length before shrinking MCP images |
| `IMGSKIM_MCP_CONCURRENCY` | `4` | Max concurrent workers (`1..8`) for multi-image MCP responses |
| `IMGSKIM_FULLPAGE_ACTION` | `block` | Set `warn` to add a hint instead of denying inline `fullPage` captures |
| `IMGSKIM_BIN` | *(in-process)* | Optional override to force hooks to invoke an external `imgskim` binary |
| `IMGSKIM_DEBUG` | `0` | Set to `1` (or pass `--debug`) for redacted diagnostics on `stderr` |
| `IMGSKIM_STATS` | `0` | Set to `1` to record local aggregate byte-savings counters only |

### Legacy Environment Variables (Backward Compatible)

The following legacy variables continue to work and are flagged by `imgskim --doctor`:

| Legacy Variable | Replacement |
| :--- | :--- |
| `CLAUDE_MCP_IMG_MIN_B64` | `IMGSKIM_MCP_MIN_B64` |
| `CLAUDE_MCP_IMG_MODE` | `IMGSKIM_MCP_MODE` |
| `AGENT_FULLPAGE_ACTION` | `IMGSKIM_FULLPAGE_ACTION` |

## Cache Cleanup

Codex and AGY reuse generated previews by source content digest and encoding settings. Replacing a file with different content creates a separate preview even if its path, size and modification time stay the same. If you use `IMGSKIM_BIN` for generated JPEGs, upgrade the external imgskim binary as well. Ordinary CLI files still use the path, modification time, size and encoding settings.

By default, Claude Code `Read` and MCP `shrink` cache qualifying copies by the authorized response bytes and encoding settings. The original inline data is temporary. These private copies can persist across sessions until cleanup. An explicit `IMGSKIM_BIN` uses a temporary inline cache, and MCP `offload` keeps only its saved file.

**Automatic cleanup is off by default.** By default, `imgskim` stores private copies in a user-private cache root (`XDG_CACHE_HOME`, `~/Library/Caches`, or `~/.cache`, falling back to the system temp directory) under `imgskim-<UID>/` with directory mode `0700` and file mode `0600` (with safe non-POSIX degradation). Set `IMGSKIM_CACHE_DIR` to choose a custom parent directory.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `IMGSKIM_CACHE_CLEANUP` | `0` | Set to `1` to enable automatic cleanup |
| `IMGSKIM_CACHE_TTL_HOURS` | `24` | Retention in whole hours (`1..87600`). Invalid values stop cleanup unless overridden with `--ttl-hours`. |
| `IMGSKIM_CACHE_SCAN_LIMIT` | `256` | Max managed-file `stat()` checks per automatic pass (resumes via cursor) |
| `IMGSKIM_CACHE_DIR` | User cache root | Custom parent directory for the private `imgskim-<UID>/` cache |

Automatic cleanup caps each call at `IMGSKIM_CACHE_SCAN_LIMIT` managed-file `stat()` checks and up to 50 expired managed (`skim-` / `mcp-`) regular-file removals, advancing a cursor so large directories continuously make forward progress (resuming from the saved offset still enumerates prior entries via `os.scandir` without calling `stat()`). Multi-image MCP offload runs cleanup at most once per batch. Originals, unrelated files, symlinks, and subdirectories are never touched.

## Local Development, Linting & Pre-commit

```bash
# Run full unit & 3-agent contract test suite
python3 -m unittest discover -s tests -v

# Lint and format check (covers extensionless bin/imgskim via pyproject.toml)
ruff check . bin/imgskim
ruff format --check . bin/imgskim

# Optional: enable local pre-commit hooks
pre-commit install
```

See [docs/RELEASING.md](./docs/RELEASING.md) for the tag-triggered release workflow and recommended branch protection settings.

## License

[MIT](./LICENSE)

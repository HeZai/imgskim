# imgskim

English | [简体中文](./README.zh-CN.md)

**Give agents smaller images and keep the originals.**

Clients that replay inline images can include the same image in multiple requests. A local cache hit saves encoding work. Session storage, images present in each request, server-side prompt cache hits, network traffic and billing each need separate measurements.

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

### Multi-turn estimate

Assume one request per turn. Add one image on each of the first ten turns and include every image so far on that turn and all later turns through turn 30. First appearances plus replays give **10 + 245 = 255** image occurrences. Use the rounded Retina measurements above, 1024 bytes per KiB and 10⁶ bytes per MB. Each image contributes `4 × ceil(bytes / 3)` ASCII Base64 characters.

| Per image | Binary bytes | Base64 characters | Total binary MB | Total Base64 MB |
| ---: | ---: | ---: | ---: | ---: |
| 5,177 KiB | 5,301,248 | 7,068,332 | 1,351.8 | 1,802.4 |
| 508 KiB | 520,192 | 693,592 | 132.6 | 176.9 |

Estimated binary reduction is **90.2%**. Ten independent sessions with one image occurrence each total 53.0 → 5.2 MB binary or 70.7 → 6.9 MB Base64. This excludes framing, transport compression, retries and client transformations. Cloud traffic, charges and prompt cache hits remain unknown. The first result of built-in Codex image generation does not go through this project's `view_image` hook. See the [client regression record](docs/regression-16.md).

## What's Included & Agent Hook Scope

Each agent supports a different upstream hook protocol. `imgskim` aligns strictly with what each agent's protocol supports:

| Component | Target & Upstream Hook Scope | What It Does |
| :--- | :--- | :--- |
| `bin/imgskim` | Shared CLI (`lib/imgskim_core.py`) | Compresses single files or batches/directories into private copies (or `--output-dir`), with `--dry-run`, `--doctor`, `--cache-status`, `--cache-clean`, `--stats`, and `--init`/`--uninstall`. Originals stay intact. |
| `hooks/codex/shrink_view_image.py` | Codex `PreToolUse` (`view_image`) | Rewrites normalized regular image paths inside `cwd` to slim WebP copies (`permissionDecision: "allow"` paired with `updatedInput`). Ignores remote URLs, `review_only`, out-of-`cwd` paths, and symlink escapes so the original tool handles authorization. |
| `hooks/claude/shrink_read_image.py` | Claude Code `PostToolUse` (`Read`) | Compresses image data returned by an authorized `Read` without re-reading user files from disk. Checks MIME first and fast-skips small JPEG/WebP with trusted dimensions. |
| `hooks/claude/shrink_mcp_image.py` | Claude Code `PostToolUse` (MCP) | Compresses Base64 MCP images via `updatedToolOutput` with bounded multi-image concurrency (preserving order & shared deadline). Uses `--no-resize` for `computer` tools to preserve click coordinates. |
| `hooks/shared/guard_fullpage.py` | Codex & Claude `PreToolUse` | Blocks (or warns on) inline `fullPage` screenshots unless a disk path (`filePath`/`filename`) is passed. |
| `hooks/agy/image_guard.py` | Antigravity `PreToolUse` (`read_file`/`view_file`) | Honors both `ImageOptions.MediaResolution` and the legacy top-level `MediaResolution`. Missing, null or blank values default to `low` (`medium` for detail keywords). Preserves other `ImageOptions`, `.orig.` bypass and symlink rules. (AGY does not support PostToolUse image rewriting.) |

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

Use `--uninstall --init all` to remove this checkout's CLI link and managed hooks together. Put `--dry-run` before or after `--init TARGET` in either direction to preview without creating directories, changing permissions, updating links, editing configs or making backups. Missing, empty or unknown targets and options in the target position fail before changes.

3. **Enable hooks** — preview and merge idempotently.

```bash
imgskim --init all --dry-run
imgskim --init all
# To revert only imgskim hooks later:
imgskim --uninstall all --dry-run
```

CLI option `--home-dir DIR` sets the configuration home for initialization, removal and per-client checks. Omit it for your home directory. An explicit empty value fails. All selected targets undergo structural, path and conflict checks before changes. Duplicate keys or invalid JSON values stop the operation. Existing empty groups, wrappers, commands from other checkouts, custom timeouts and custom status messages are preserved. Preview lists additions, updates, retained scripts or removal counts. Check wrapper and short timeout warnings manually. No configured commands run and no timeout is adjusted. Examples allow 20 seconds for image processing and 5 for lightweight guards.

Each file is replaced atomically after a private sibling backup (`.bak.*`, 0600) of any previous version. Removal checks the latest backup for pre-existing empty objects and event lists without restoring commands. A write failure reports the affected client, completed clients and backups. Earlier changes remain in place. To restore them, review and copy each backup over its corresponding config. Use `--uninstall` to remove managed entries from newly created files that had no previous version.

**Windows** users can run the CLI from the repository root without the Bash installer. The following commands require Python 3.9+ on `PATH`.

```powershell
py -3 bin/imgskim --init all --dry-run
py -3 bin/imgskim --init all
py -3 bin/imgskim --uninstall all --dry-run
```

Use `python` in place of `py -3` if the launcher is unavailable. Windows setup uses the same lookup order for hooks and sets `commandWindows` for Codex. Per-client diagnostics flag Windows commands generated by the old installer as `legacy`. Run `--init all --dry-run --json` to see the scripts listed under `update`. Omit `--dry-run` to update managed commands while keeping custom timeouts, wrappers and arguments.

If the Windows clone path contains `$` or a backtick, setup passes the script path directly through [Claude Code's `args` field](https://code.claude.com/docs/en/hooks#exec-form-and-shell-form) to avoid shell expansion. This requires Claude Code 2.1.139 or later.

For manual setup, merge the snippets in [`examples/`](./examples/) and replace `/path/to/imgskim` with your clone path. On Windows use forward slashes (e.g. `C:/My Tools/imgskim`) and adjust the Python command for your installation.

- **Codex**: `~/.codex/hooks.json` ← [`examples/codex-hooks.json`](./examples/codex-hooks.json)
- **Claude Code**: `~/.claude/settings.json` ← [`examples/claude-settings-hooks.json`](./examples/claude-settings-hooks.json)
- **Antigravity**: `~/.gemini/config/hooks.json` ← [`examples/agy-hooks.json`](./examples/agy-hooks.json)
- **Chrome DevTools MCP** (recommended alongside hooks): [`examples/chrome-devtools-mcp.json`](./examples/chrome-devtools-mcp.json)

4. **Verify your environment:**

```bash
imgskim --doctor
imgskim --doctor all --json
imgskim --doctor codex --home-dir ./sandbox
```

The basic check covers local scripts, encoders and cache without requiring client installations. Select `codex`, `claude`, `agy` or `all` to check configuration as well. Missing, incomplete, unreadable, invalid or duplicate entries and broken scripts produce a nonzero exit. A `wrapped` result requires manual verification. Host trust and execution remain `unknown`. Follow the per-client hints to inspect hooks and actual images. No trust is granted.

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

The CLI, Codex, and Claude Code use a copy only if its actual file size is **at least 5% smaller** than the original. This includes resized images and cache hits. For a 1,000-byte original, 950 bytes qualifies and 951 bytes does not.

If no candidate meets the threshold, the CLI returns the original path, dimensions, and byte count with `changed=false` and `reason=no_gain`. It publishes no copy, even with `--output-dir`. The original may exceed the target long edge. Hooks leave the path or inline image unchanged. MCP `offload` still saves the original bytes.

### Adaptive lossless WebP for PNGs

The first pass uses the normal (1280px, q78) or detail (2048px, q85) settings, including any size or quality overrides. Only when a PNG misses the 5% threshold and `cwebp` is available does imgskim retry once with `-z 7`, reading the original PNG again. Both passes share one timeout and the same resize policy. Lossless encoding preserves the **resized pixels**. With `--no-resize` or MCP computer-use, both passes keep the original dimensions and coordinates. If the retry fails, runs out of time, or misses the threshold, imgskim keeps the original.

The [synthetic regression samples](tests/png_samples.py) were measured on macOS with `cwebp 1.6.0` at 2560×1440 → 2048×1152. Times are medians of seven runs without cache hits, excluding image generation.

| Sample | PNG | First pass (q85) | Final WebP | First pass / total time |
| --- | ---: | ---: | ---: | ---: |
| Nine charts | 134.8 KiB | 202.5 KiB | 93.8 KiB (−30.5%) | 104 / 221 ms |
| Code screenshot | 152.7 KiB | 112.0 KiB | 112.0 KiB (−26.6%) | 90 / 90 ms |

The separate [issue #3 reference chart](https://github.com/HeZai/imgskim/issues/3) measured 143.9 → 203.9 → 98.5 KiB in about 225 ms. Results vary by image, encoder build, and machine.

### Orientation and animation

JPEGs with EXIF orientation 2–8 or uncertain orientation keep the original (`exif_orientation`). Orientation 1 and untagged JPEGs remain eligible. GIF, PNG, WebP and TIFF transcoding is limited to confirmed static, single-page images. Multi-frame GIFs, APNGs, animated WebPs, multi-page TIFFs and incomplete animation controls keep the input (`animated` or `invalid_animation`) before any cache lookup. `--no-resize` and MCP computer preserve dimensions and orientation. Pixel values may change and clients can apply their own transformations.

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
| `IMGSKIM_MCP_MIN_B64` | `180000` | Inclusive per-image Base64 character threshold for compression. Saving files is independent of this threshold. |
| `IMGSKIM_MCP_CONCURRENCY` | `4` | Max concurrent workers (`1..8`) for multi-image MCP responses |
| `IMGSKIM_FULLPAGE_ACTION` | `block` | Set `warn` to add a hint instead of denying inline `fullPage` captures |
| `IMGSKIM_BIN` | *(in-process)* | Optional override to force hooks to invoke an external `imgskim` binary |
| `IMGSKIM_DEBUG` | `0` | Set to `1` (or pass `--debug`) for redacted diagnostics on `stderr` |
| `IMGSKIM_STATS` | `0` | Set to `1` to record local aggregate byte-savings counters only |
| `IMGSKIM_STATS_DIR` | Private cache directory | Exact directory for `stats.json` and `.stats.lock` |

Collection is opt-in. Updates and resets share a lock. Complete, valid legacy aggregates are accepted. Conflicting files, links and unsafe directories are preserved with a warning. Choose a dedicated private directory to resolve a conflict. Both `--stats` and `--reset-stats` exit nonzero on conflicts. Stats store no paths, images or cloud costs. Debugging is off by default. Events, reasons and short path digests go to stderr without filenames, URIs or arbitrary MIME values.

MCP `shrink` keeps malformed image blocks. In `offload` mode, bypassed, below-threshold or unprofitable images retain their original response bytes on disk. Unknown MIME types use `.bin`. Missing data, invalid Base64 and write failures produce error text only. Other blocks remain in order.

### Legacy Environment Variables (Backward Compatible)

The following legacy variables continue to work and are flagged by `imgskim --doctor`:

| Legacy Variable | Replacement |
| :--- | :--- |
| `CLAUDE_MCP_IMG_MIN_B64` | `IMGSKIM_MCP_MIN_B64` |
| `CLAUDE_MCP_IMG_MODE` | `IMGSKIM_MCP_MODE` |
| `AGENT_FULLPAGE_ACTION` | `IMGSKIM_FULLPAGE_ACTION` |

## Cache Cleanup

The CLI and Codex key local copies by path, content digest, dimensions, quality, resizing policy and encoder. Replacing a file without changing size or timestamps still invalidates the old copy. If a source change is detected during processing, the original path is returned. Both cache hits and fresh candidates must pass format, decoding, dimension and savings checks. A damaged entry is rebuilt within the existing budget or the input is kept.

By default, Claude Code `Read` and MCP `shrink` cache qualifying copies by the authorized response bytes and encoding settings. The original inline data is temporary. These private copies can persist across sessions until cleanup. An explicit `IMGSKIM_BIN` uses a temporary inline cache, and MCP `offload` keeps only its saved file.

**Automatic cleanup is off by default.** By default, `imgskim` stores private copies in a user-private cache root (`XDG_CACHE_HOME`, `~/Library/Caches`, or `~/.cache`, falling back to the system temp directory) under `imgskim-<UID>/` with directory mode `0700` and file mode `0600` (with safe non-POSIX degradation). Set `IMGSKIM_CACHE_DIR` to choose a custom parent directory.

An unusable, unwritable or unsafe default root falls back to the same private directory name under the system temp root. Invalid explicit roots or managed directories with symlinks, unsafe ownership or permissions are rejected. Inline processing may still use a private temporary directory for that invocation. Failed persistent offloads return text only. Status, diagnostics and previews never create probe directories.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `IMGSKIM_CACHE_CLEANUP` | `0` | Set to `1` to enable automatic cleanup |
| `IMGSKIM_CACHE_TTL_HOURS` | `24` | Retention in whole hours (`1..87600`). Invalid values stop cleanup unless overridden with `--ttl-hours`. |
| `IMGSKIM_CACHE_SCAN_LIMIT` | `256` | Max managed-file `stat()` checks per automatic pass (resumes via cursor) |
| `IMGSKIM_CACHE_DIR` | User cache root | Custom parent directory for the private `imgskim-<UID>/` cache |

Automatic cleanup caps each call at `IMGSKIM_CACHE_SCAN_LIMIT` managed-file `stat()` checks and up to 50 expired managed (`skim-` / `mcp-`) regular-file removals, advancing a cursor so large directories continuously make forward progress (resuming from the saved offset still enumerates prior entries via `os.scandir` without calling `stat()`). Multi-image MCP offload runs cleanup at most once per batch. Originals, unrelated files, symlinks, and subdirectories are never touched.

The first batch item that reaches the cache triggers cleanup, protecting all batch inputs and aliases. Manual cleanup reports removed, remaining and failed counts. Concurrent disappearances count neither as removals nor failures. Inspection, deletion or cursor errors produce a nonzero exit. Unknown remaining counts use JSON `null`. Preview leaves files and the cursor untouched.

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

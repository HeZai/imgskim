# Hook Contract Fixtures (`v1`)

Versioned input/output contract samples for verifying compatibility and safe degradation across all three supported agents:

| File | Agent / Hook | Upstream Protocol Reference |
| :--- | :--- | :--- |
| `v1/codex.json` | Codex `PreToolUse` (`view_image`) and `PostToolUse` (`image_genimagegen`) | [Codex CLI hooks](https://learn.chatgpt.com/docs/hooks#posttooluse) pair `permissionDecision` with `updatedInput` on reads and preserve the generation result. |
| `v1/claude_read.json` | Claude Code `PostToolUse` (`Read`) | Claude Code hooks protocol (`hookSpecificOutput.updatedToolOutput` for image Read response) |
| `v1/claude_mcp.json` | Claude Code `PostToolUse` (MCP) | Claude Code / MCP `ImageContent` & Anthropic `ImageBlock` (`updatedToolOutput`) |
| `v1/agy.json` | Antigravity (AGY) `PreToolUse` (`read_file`/`view_file`) and `PostToolUse` (`generate_image`) | [AGY hooks](https://antigravity.google/docs/hooks/#posttooluse) set `overwrite.ImageOptions.MediaResolution` and optionally the read path. The generation result stays intact. |
| `v1/fullpage_guard.json` | Shared `PreToolUse` (`guard_fullpage`) | Claude Code & Codex `PreToolUse` (`deny` / `additionalContext`) |

All fixtures include both standard rewrite cases and compatibility/degradation cases (malformed fields, unknown MIME types, missing keys, non-object payloads).

`expect_preview_for` checks that the source stays intact and the isolated cache contains a qualifying preview. Paired with `expect_empty`, it checks that preloading the preview leaves the tool output untouched. On a read, it checks that the hook returns the cached path.

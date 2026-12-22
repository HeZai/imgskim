# Hook Contract Fixtures (`v1`)

Versioned input/output contract samples for verifying compatibility and safe degradation across all three supported agents:

| File | Agent / Hook | Upstream Protocol Reference |
| :--- | :--- | :--- |
| `v1/codex.json` | Codex `PreToolUse` (`view_image`) | Codex CLI hooks protocol (`hookSpecificOutput.permissionDecision` + `updatedInput`) |
| `v1/claude_read.json` | Claude Code `PostToolUse` (`Read`) | Claude Code hooks protocol (`hookSpecificOutput.updatedToolOutput` for image Read response) |
| `v1/claude_mcp.json` | Claude Code `PostToolUse` (MCP) | Claude Code / MCP `ImageContent` & Anthropic `ImageBlock` (`updatedToolOutput`) |
| `v1/agy.json` | Antigravity (AGY) `PreToolUse` (`read_file`/`view_file`) | Antigravity hook protocol (`decision` + `overwrite.ImageOptions.MediaResolution`) |
| `v1/fullpage_guard.json` | Shared `PreToolUse` (`guard_fullpage`) | Claude Code & Codex `PreToolUse` (`deny` / `additionalContext`) |

All fixtures include both standard rewrite cases and compatibility/degradation cases (malformed fields, unknown MIME types, missing keys, non-object payloads).

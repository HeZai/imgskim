# Hook contract fixtures for v1

This directory contains versioned input and output contract samples that verify compatibility and fallback behavior for Codex, Claude Code, and Antigravity:

| File | Agent and hook | Upstream protocol reference |
| :--- | :--- | :--- |
| `v1/codex.json` | Codex `PreToolUse` on `view_image` | Codex CLI hooks protocol using `hookSpecificOutput.permissionDecision` and `updatedInput` |
| `v1/claude_read.json` | Claude Code `PostToolUse` on `Read` | Claude Code hooks protocol using `hookSpecificOutput.updatedToolOutput` for image Read responses |
| `v1/claude_mcp.json` | Claude Code `PostToolUse` on MCP | Claude Code and MCP `ImageContent` and Anthropic `ImageBlock` using `updatedToolOutput` |
| `v1/agy.json` | Antigravity `PreToolUse` on `read_file` and `view_file` | Antigravity hook protocol using `decision` and `overwrite.ImageOptions.MediaResolution` |
| `v1/fullpage_guard.json` | Shared `PreToolUse` on `guard_fullpage` | Claude Code and Codex `PreToolUse` using `deny` and `additionalContext` |

Every fixture includes standard rewrite cases and fallback cases covering malformed fields, unknown MIME types, missing keys, and non-object payloads.

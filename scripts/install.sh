#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
TARGET="${BIN_DIR}/imgskim"

if [[ -e "${TARGET}" || -L "${TARGET}" ]]; then
  if [[ ! -L "${TARGET}" || ! "${TARGET}" -ef "${REPO_DIR}/bin/imgskim" ]]; then
    echo "安装中止，已有文件或其他链接占用 ${TARGET}，请先确认并手动移走。" >&2
    exit 1
  fi
fi

mkdir -p "${BIN_DIR}"
chmod +x \
  "${REPO_DIR}/bin/imgskim" \
  "${REPO_DIR}/hooks/codex/shrink_view_image.py" \
  "${REPO_DIR}/hooks/claude/shrink_read_image.py" \
  "${REPO_DIR}/hooks/claude/shrink_mcp_image.py" \
  "${REPO_DIR}/hooks/shared/guard_fullpage.py" \
  "${REPO_DIR}/hooks/agy/image_guard.py"

if [[ ! -L "${TARGET}" ]]; then
  ln -s "${REPO_DIR}/bin/imgskim" "${TARGET}"
fi
echo "Linked: ${BIN_DIR}/imgskim -> ${REPO_DIR}/bin/imgskim"

if command -v cwebp >/dev/null 2>&1 || [ -x /opt/homebrew/bin/cwebp ] || [ -x /usr/local/bin/cwebp ]; then
  echo "Encoder: cwebp detected (WebP enabled)"
elif [ -x /usr/bin/sips ]; then
  echo "Encoder: cwebp not found, will fall back to macOS sips (JPEG). Install WebP via: brew install webp"
elif command -v ffmpeg >/dev/null 2>&1; then
  echo "Encoder: cwebp not found, will fall back to ffmpeg (WebP)."
else
  echo "Warning: no encoder found (cwebp/sips/ffmpeg). Install libwebp (e.g. brew install webp / apt install webp)."
fi

echo ""
echo "Next step: merge the hook snippets under ${REPO_DIR}/examples/ into:"
echo "  - Codex:       ~/.codex/hooks.json"
echo "  - Claude Code: ~/.claude/settings.json"
echo "  - Antigravity: ~/.gemini/config/hooks.json"
echo "Replace /path/to/imgskim with: ${REPO_DIR}"

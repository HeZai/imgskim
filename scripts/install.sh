#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
TARGET="${BIN_DIR}/imgskim"

DRY_RUN=0
UNINSTALL=0
INIT_AGENT=""

usage() {
  cat <<'EOF'
Usage: install.sh [--dry-run] [--uninstall] [--init codex|claude|agy|all]

Options:
  --dry-run                Preview actions without modifying files
  --uninstall              Remove ~/.local/bin/imgskim if it links to this repo
  --init <agent|all>       Idempotently merge hooks into agent config (with backup)
  -h, --help               Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    --init)
      if [[ $# -lt 2 ]]; then
        echo "Missing argument for --init (codex|claude|agy|all)" >&2
        exit 2
      fi
      case "$2" in
        codex|claude|agy|all) INIT_AGENT="$2" ;;
        *)
          echo "--init 需要有效目标 (codex|claude|agy|all)" >&2
          exit 2
          ;;
      esac
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

# 检测 Python 3.9+ 是否可用
if ! command -v python3 >/dev/null 2>&1; then
  echo "错误：未在 PATH 中找到 python3（需要 Python 3.9+）。 / Error: python3 not found in PATH (requires Python 3.9+)." >&2
  exit 1
fi

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "错误：检测到 Python ${PY_VER}，需要 Python 3.9+。 / Error: Python ${PY_VER} found, requires Python 3.9+." >&2
  exit 1
fi
echo "Python: ${PY_VER} ($(command -v python3))"

# Bash 3.2 在 set -u 下不能展开空数组，始终保留必选的 Agent 参数。
HOOK_ARGS=("${INIT_AGENT}")
if [[ "${DRY_RUN}" -eq 1 ]]; then
  HOOK_ARGS+=(--dry-run)
fi

# 配置无效时，在修改仓库权限与 CLI 链接前退出。
if [[ -n "${INIT_AGENT}" && "${DRY_RUN}" -eq 0 ]]; then
  ACTION=--init
  if [[ "${UNINSTALL}" -eq 1 ]]; then
    ACTION=--uninstall
  fi
  python3 "${REPO_DIR}/bin/imgskim" "${ACTION}" "${INIT_AGENT}" --dry-run >/dev/null
fi

if [[ "${UNINSTALL}" -eq 1 ]]; then
  if [[ -L "${TARGET}" && "${TARGET}" -ef "${REPO_DIR}/bin/imgskim" ]]; then
    if [[ "${DRY_RUN}" -eq 1 ]]; then
      echo "[dry-run] Would remove symlink: ${TARGET}"
    else
      rm "${TARGET}"
      echo "Removed symlink: ${TARGET}"
    fi
  elif [[ -e "${TARGET}" || -L "${TARGET}" ]]; then
    echo "跳过移除：${TARGET} 不是指向本仓库的链接。 / Skipping: ${TARGET} does not point to this repo." >&2
    exit 1
  else
    echo "Nothing to remove: ${TARGET} does not exist."
  fi

  if [[ -n "${INIT_AGENT}" ]]; then
    python3 "${REPO_DIR}/bin/imgskim" --uninstall "${HOOK_ARGS[@]}"
  fi
  exit 0
fi

if [[ -e "${TARGET}" || -L "${TARGET}" ]]; then
  if [[ ! -L "${TARGET}" || ! "${TARGET}" -ef "${REPO_DIR}/bin/imgskim" ]]; then
    echo "安装中止，已有文件或其他链接占用 ${TARGET}，请先确认并手动移走。" >&2
    exit 1
  fi
fi

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[dry-run] Would ensure directory: ${BIN_DIR}"
  echo "[dry-run] Would chmod +x CLI and hook scripts under ${REPO_DIR}"
  echo "[dry-run] Would link: ${TARGET} -> ${REPO_DIR}/bin/imgskim"
else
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
fi

case ":${PATH}:" in
  *":${BIN_DIR}:"*) ;;
  *)
    echo "提示：${BIN_DIR} 不在当前 PATH 中，可将其加入 shell 配置。 / Note: ${BIN_DIR} is not in PATH."
    ;;
esac

if command -v cwebp >/dev/null 2>&1 || [ -x /opt/homebrew/bin/cwebp ] || [ -x /usr/local/bin/cwebp ] || [ -x /usr/bin/cwebp ]; then
  echo "Encoder: cwebp detected (WebP enabled)"
elif [ -x /usr/bin/sips ]; then
  echo "Encoder: cwebp not found, will fall back to macOS sips (JPEG). Install WebP via: brew install webp"
elif command -v ffmpeg >/dev/null 2>&1 || [ -x /opt/homebrew/bin/ffmpeg ] || [ -x /usr/local/bin/ffmpeg ] || [ -x /usr/bin/ffmpeg ]; then
  echo "Encoder: cwebp not found, will fall back to ffmpeg (WebP)."
else
  echo "Warning: no encoder found (cwebp/sips/ffmpeg). Install libwebp (e.g. brew install webp / apt install webp)."
fi

if [[ -n "${INIT_AGENT}" ]]; then
  python3 "${REPO_DIR}/bin/imgskim" --init "${HOOK_ARGS[@]}"
else
  echo ""
  echo "Next step: merge the hook snippets under ${REPO_DIR}/examples/ into:"
  echo "  - Codex:       ~/.codex/hooks.json"
  echo "  - Claude Code: ~/.claude/settings.json"
  echo "  - Antigravity: ~/.gemini/config/hooks.json"
  echo "Replace /path/to/imgskim with: ${REPO_DIR}"
  echo "Or run: imgskim --init all --dry-run"
fi

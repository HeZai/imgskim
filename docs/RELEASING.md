# Releasing & Branch Protection Guide / 发布与分支保护说明

## Release Process / 发布流程

Releases are triggered **only** by pushing an explicit semantic version tag matching `v*` (e.g., `v0.2.0`).

1. Update `VERSION` in `lib/imgskim_core.py` (e.g., `VERSION = "0.2.0"`).
2. Ensure all local checks pass:
   ```bash
   python3 -m unittest discover -s tests -v
   ruff check . bin/imgskim
   ruff format --check . bin/imgskim
   bash -n scripts/install.sh
   ```
3. Merge the version-bump PR to `main`.
4. Create and push an annotated tag matching `v<VERSION>`:
   ```bash
   git tag -a v0.2.0 -m "Release v0.2.0"
   git push origin v0.2.0
   ```
5. `.github/workflows/release.yml` automatically:
   - Verifies the tag name matches `lib/imgskim_core.py`'s `VERSION`.
   - Runs `unittest`, `ruff`, and `bash -n` with `cwebp` installed.
   - Builds `imgskim-<tag>.tar.gz` and `SHA256SUMS.txt` and verifies the checksum.
   - Publishes the GitHub Release using minimal job-level `contents: write` permission.

## `main` 分支保护

[GitHub Ruleset](https://github.com/HeZai/imgskim/rules/30215730) 仅适用于 `main`，不限制其他分支或版本标签。
所有人（包括仓库管理员）都必须通过 PR 更新 `main`，不能直接推送新提交。

合并前，GitHub Actions 提供的以下三项必需检查须全部通过。

- `Test (ubuntu-24.04, Python 3.9)`
- `Test (ubuntu-latest, Python 3.12)`
- `Ruff Lint & Format`（Ruff 检查与格式校验、JSON 解析、安装脚本语法检查）

有合并权限的 PR 作者可以自行合并，无需他人批准（所需批准数为 0），也无需先同步最新的 `main`。
macOS 验证在合入 `main` 后运行，不阻塞 PR 合并。

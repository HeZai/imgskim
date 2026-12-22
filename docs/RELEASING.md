# Releasing & Branch Protection Guide / 发布与分支保护说明

## CI 触发与验证矩阵

| 事件 | 并行任务数 | 验证内容 |
| --- | ---: | --- |
| 普通开发分支推送 | 0 | 不自动运行 CI |
| PR 创建、重新打开或更新提交 | 3 | 两组 Linux 测试与静态检查，文档改动也执行 |
| 每次推送到 `main` | 4 | PR 的三项检查与一组 macOS 测试 |
| Actions → CI → Run workflow | 4 | 与 `main` 相同，手动结果不能用于发布 |
| 推送 `v*` 标签 | 0 | 只触发 Release |

同一 PR 的新提交会取消旧运行。每次 `main` 推送和手动运行各自保留。Linux 分别使用 Ubuntu 24.04 与 Python 3.9、Ubuntu latest 与 Python 3.12。静态检查集中执行 Ruff 检查和格式校验、JSON 解析及安装脚本语法检查。

### 核对 macOS 结果与耗时

在 Actions → CI 按事件和提交 SHA 找到运行。打开唯一的 `macos-latest` 任务，分别记录 Python 3.9 和 3.12 测试步骤的结果和用时。两个版本在同一台运行器上依次执行，均须通过。首次运行从 CI 创建到 macOS 任务开始的时间单列为排队等待（含调度）。重跑时从本次尝试开始计时，避免计入人工等待时间。

各环境先检查 `cwebp`，macOS 还会检查 `sips`。在测试日志中核对用例总数、跳过项及原因。Linux 预期会跳过需要 `sips` 的 TIFF 回退测试，macOS 两个版本均应实际执行该测试。

### macOS 未分配到运行器时

在原 `main` 的 `push` 运行中确认提交 SHA 和运行器分配错误，选择 **Re-run jobs → Re-run failed jobs** 保留已成功的任务。查看同一运行的最新尝试，核对两组 Linux 测试、静态检查和 macOS 两个版本均已通过。若 Release 已停止，再重跑同一标签的完整 Release，无需重打标签。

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

## Recommended Branch Protection for `main` / 建议的 `main` 分支保护规则

Configure the following rules in GitHub Repository Settings → Branches (or Rulesets):

- **Require a pull request before merging** (with at least 1 approving review for team repos).
- **Require status checks to pass before merging**:
  - `Test (ubuntu-24.04, Python 3.9)`
  - `Test (ubuntu-latest, Python 3.12)`
  - `Test (macos-latest, Python 3.9)`
  - `Test (macos-latest, Python 3.12)`
  - `Ruff Lint & Format`
- **Require branches to be up to date before merging**.
- **Disallow force pushes** and **disallow branch deletion** on `main`.
- **Protect version tags (`v*`)** so only maintainers can create or delete release tags.

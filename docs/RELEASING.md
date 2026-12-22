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

## 发布流程

1. 在版本 PR 中更新 `lib/imgskim_core.py` 的 `VERSION`，例如 `0.2.0`，并完成本地检查。

   ```bash
   python3 -m unittest discover -s tests -v
   ruff check . bin/imgskim
   ruff format --check . bin/imgskim
   bash -n scripts/install.sh
   ```

2. 合入 `main` 后即可推送 `v<VERSION>` 标签。用目标合并提交的完整 SHA 替换下方占位符，即使 `main` 已前进也能选中正确版本。

   ```bash
   git fetch origin main
   git tag -a v0.2.0 -m "Release v0.2.0" "合并提交的完整SHA"
   git push origin refs/tags/v0.2.0
   ```

3. 在 Actions → Release 查看标签解析出的提交 SHA 和对应 CI 链接。同一标签串行发布。只读任务核对 `VERSION`，只接受 `ci.yml` 中同一 SHA 的 `main` 推送所触发的最新运行及其最新尝试。部分重跑时，每项任务使用该运行内最近一次结果。Linux 两个版本、静态检查和 macOS 两个版本的必要步骤均须成功。
4. 验证通过后，记录 CI 运行 ID 和尝试号。发布任务从固定 SHA 生成 `imgskim-<标签>.tar.gz`，生成并自检 `SHA256SUMS.txt`。只有发布任务拥有写权限。
5. 上传前先确认版本不存在，再查询一次同一 SHA 的最新 `main` 推送 CI，要求运行 ID 和尝试号与初验一致且仍为成功状态。最后核对远端标签仍指向该提交，随后上传两个附件并自动生成发布说明。

### 等待上限与恢复

- **没有匹配运行**时最多查找 2 分钟。请核对合并提交与原 `main` 推送记录。若记录确实不存在，则缺少发布依据，PR 和手动运行均不能替代。
- **正在排队或执行**时，从找到运行起最多等待 35 分钟，查找时间另计。运行失败、取消、跳过必要步骤或无法核实结果时立即停止。根据日志链接检查原运行，必要时只重跑失败任务。改动 CI 任务名或必要步骤名时，同步更新 `scripts/check_release_ci.py` 和发布验证用例。
- **发布前复核**不再等待。若发布任务排队或打包期间出现新运行或重跑，即使新结果已成功，也会停止发布。记录消失、状态不再成功或查询失败同样会停止。
- 原运行全部通过后，在同一标签的 Release 选择 **Re-run jobs → Re-run all jobs**，无需重打标签。仅重跑发布任务会因未重新验证而停止。
- 标签不匹配、移动、消失或已有同名版本时，先核对标签历史与现有附件。流程不会重建标签或覆盖已有版本。建议将 `v*` 标签的创建权限限制给维护者，并禁止移动和删除。
- 若触发时完整 CI 已通过，记录 Release 从创建到完成的耗时（含排队），目标为 30 秒内。没有符合条件的真实发布样本时标记为待验证。

## `main` 分支保护

[GitHub Ruleset](https://github.com/HeZai/imgskim/rules/30215730) 仅适用于 `main`，不限制其他分支或版本标签。
所有人（包括仓库管理员）都必须通过 PR 更新 `main`，不能直接推送新提交。

合并前，GitHub Actions 提供的以下三项必需检查须全部通过。

- `Test (ubuntu-24.04, Python 3.9)`
- `Test (ubuntu-latest, Python 3.12)`
- `Ruff Lint & Format`（Ruff 检查与格式校验、JSON 解析、安装脚本语法检查）

有合并权限的 PR 作者可以自行合并，无需他人批准（所需批准数为 0），也无需先同步最新的 `main`。
macOS 验证在合入 `main` 后运行，不阻塞 PR 合并。

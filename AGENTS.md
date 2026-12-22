# Repository Guidelines

## 目录与模块职责

- `bin/imgskim` 负责解析 CLI 参数和输出结果。图片探测、编码与批处理放在 `lib/imgskim_core.py`，缓存和统计放在 `lib/imgskim_common.py`。
- `hooks/{codex,claude,agy}/` 适配各端协议，`hooks/shared/` 存放整页截图保护逻辑。共用转码逻辑放在 `lib/imgskim_hook.py`，配置安装与卸载由 `lib/imgskim_setup.py` 负责。
- `examples/` 提供 JSON 配置示例。修改公开参数或配置时，同步更新相关示例、`README.md` 和 `README.zh-CN.md`。

## 本地开发与检查

使用 Python 3.9+，运行时仅依赖 Python 标准库。无需构建，在仓库根目录直接运行。建议安装 `cwebp`，否则部分编码测试会跳过。

| 命令 | 用途 |
| --- | --- |
| `./bin/imgskim --doctor` | 检查编码器、缓存和 Hook 配置 |
| `./bin/imgskim screenshot.png --dry-run --json` | 用本地图片预览处理结果，不写入输出文件 |
| `python3 -m unittest discover -s tests -v` | 运行单元测试和 Hook 契约测试 |
| `ruff check . bin/imgskim` | 检查 Python 代码和无扩展名的 CLI 入口 |
| `ruff format --check . bin/imgskim` | 校验格式，不改写文件 |
| `bash -n scripts/install.sh` | 检查安装脚本语法 |

## 编码规范

按 `pyproject.toml` 的 Ruff 配置使用 4 个空格缩进、双引号，目标行宽为 120 字符。函数和变量用 `snake_case`，类用 `CapWords`，常量用 `UPPER_CASE`。保持 Python 3.9 兼容。

生成压缩副本时保留原图。清理缓存时只处理受管的 `skim-` 和 `mcp-` 普通文件，跳过符号链接和子目录。

## 测试约定

在 `tests/test_*.py` 中使用 `unittest.TestCase`，方法以 `test_` 开头。沿用临时目录和合成图片，隔离用户配置与缓存。修改 Hook 协议时，在 `tests/fixtures/contracts/v1/` 补充 JSON 样例，覆盖正常改写和异常输入回退。

CI 在 Ubuntu 和 macOS 上分别测试 Python 3.9 与 3.12，并校验 JSON、安装脚本和 Ruff 规则。当前未设置覆盖率门槛。

## 提交与拉取请求

沿用历史中的 `feat:`、`fix:`、`ci:` 前缀，简述变更效果，例如 `fix: 保留原图并跳过越界符号链接`。

向 `main` 提交 PR 时，说明变更动机、影响范围和验证结果，有关联工单时附上链接。涉及 CLI 或 Hook 输出变化时，提供脱敏的前后对比，注明跳过的测试及原因。

## Agent skills

### Issue tracker

工单和规格记录在 `HeZai/imgskim` 的 GitHub Issues，操作见 `docs/agents/issue-tracker.md`。

### Triage labels

分诊使用五个默认状态标签，映射见 `docs/agents/triage-labels.md`。

### Domain docs

全仓共用根目录的 `GLOSSARY.md` 和 `docs/adr/`，读取规则见 `docs/agents/domain.md`。

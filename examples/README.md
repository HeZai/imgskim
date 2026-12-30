# 三端配置示例

批量压缩截图可用 `imgskim ./screenshots --recursive --jobs 4 --json`。并发数为 1 到 4，默认 1。仅批量写入私有缓存时启用，输出按输入顺序排列，不影响 `IMGSKIM_MCP_CONCURRENCY`。

直接运行以下命令，可在独立目录检查当前仓库路径渲染后的规则。第一条只预览安装，第二条仅写入临时配置，第三条对照模板检查配置，第四条预览卸载，全程不启动客户端。退出临时环境后可自行清理示例目录。

```bash
sample_home="$(mktemp -d)"
./bin/imgskim --init all --home-dir "$sample_home" --dry-run
./bin/imgskim --init all --home-dir "$sample_home"
./bin/imgskim --doctor all --home-dir "$sample_home" --json
./bin/imgskim --uninstall all --home-dir "$sample_home" --dry-run
```

| 配置片段 | 客户端配置 | 示例超时 |
| --- | --- | --- |
| [Codex](codex-hooks.json) | `.codex/hooks.json` | 读图 20 秒，整页保护 5 秒 |
| [Claude Code](claude-settings-hooks.json) | `.claude/settings.json` | Read、MCP 20 秒，整页保护 5 秒 |
| [Antigravity](agy-hooks.json) | `.gemini/config/hooks.json` | 分辨率保护 5 秒 |

Claude Code 默认使用 `updatedToolOutput`。旧版客户端如 2.1.120 可用 `IMGSKIM_MCP_LEGACY_OUTPUT=1 claude` 启动，让 MCP 图片 Hook 改用 `updatedMCPToolOutput`，Read 保持原样。需要让小图也参与压缩判断时，可在启动前设 `IMGSKIM_MCP_MIN_B64=0`。

Windows 可在仓库根目录运行 `py -3 bin/imgskim --init all --dry-run --json`。如无 `py` 启动器，改用 `python`。遇到自检状态 `legacy` 时，先核对预览中的 `update`。安装器为 Codex 生成 `commandWindows`，手动配置时请将脚本路径写成 `C:/My Tools/imgskim/...` 这样的正斜杠形式。

手动合并时将 `/path/to/imgskim` 替换为本机仓库绝对路径，保留命令中的引号。已有包装、同脚本规则或更短的超时请先核对，避免重复安装。自检结果中的 `clients` 给出配置状态，`trusted` 与 `executed` 为 `unknown` 时需要在客户端确认。详见[三端验证方法](../docs/regression-16.md)。

使用 [Codex 默认模板](codex-hooks.json) 时，`view_image` 可直接通过绝对路径读取项目目录外的本地图片，无需单独配置目录。详见[中文说明](../README.zh-CN.md#codex-本地图片)和[英文说明](../README.md#local-images-in-codex)。

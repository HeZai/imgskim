# v0.1.1 审核整改回归记录

[父工单 #16](https://github.com/HeZai/imgskim/issues/16) 的基线为 `aa64ea9`。2026-12-23 在 macOS 上用 Python 3.9.6、cwebp/dwebp 1.6.0、Codex CLI 0.179.0、Claude Code 2.1.355 和 Antigravity 1.6.2 验证。机器上的 FFmpeg 9.0.2 未通过 WebP 试编码，主要结果来自 cwebp。下列体积均为本机读数。

## 自动化与协议回放

在仓库根目录运行 `python3 -B -m unittest discover -s tests -v`。测试使用临时主目录和缓存。无 cwebp 时部分编码测试跳过，macOS 专用回退需要 sips。客户端和付费账号均不参与 CI。

| 子工单 | 可复查的入口 | 检查项 |
| --- | --- | --- |
| #19 | [StatsTests](../tests/test_storage.py)、[原格式预览](../tests/test_contracts.py) | 默认和自定义目录、同名 JSON 与链接、暂停写入与重置、12 个进程、替换失败 |
| #20 | [InstallerTests](../tests/test_setup.py) | 临时仓库、四个目标、安装和卸载、参数前后顺序、文件内容和模式快照 |
| #21、#22 | [ImageCacheTests](../tests/test_images.py) | 同大小同时间换图、冷暖缓存、编码和发布时换图、宽松权限、JPEG 截断后补结束标记、错误格式或尺寸、只按授权响应恢复 |
| #23、#24 | [CleanupTests 和 CacheLocationTests](../tests/test_storage.py)、[批次保护](../tests/test_contracts.py) | 首项跳过、删除和扫描失败、续扫、硬链接、默认根回退、显式目录拒绝 |
| #25、#26 | [SetupTests](../tests/test_setup.py) | 三端预检、第二次替换失败、备份可恢复、包装、超时、重复、敏感值、组与扩展字段保留 |
| #27、#28 | [PreservationTests](../tests/test_images.py) | 方向与帧序、损坏控制信息、混合批次、原路径、原图块、转存原字节 |
| #29、#30 | [ProtocolTests](../tests/test_protocol.py)、[v1 契约](../tests/fixtures/contracts/v1/) | 阈值边界、异常降级、并发保序、敏感标记、整页保护 |
| #31 | [双语测算](../tests/test_replay.py)、[回环脚本](../tests/client_probe.py) | 重算二进制与 Base64，各端独立对照 |

[既有回归](../tests/test_contracts.py)另覆盖 1000 字节原图的 949、950、951 字节边界，PNG 的单次无损重试、共享超时、缓存修复、原文件保护和最终采用统计。脚本回放通过标准输入输出核对协议，不能单凭返回 JSON 证明宿主已采纳。

### 独立解码核对

用 Python 3.12.14 和 Pillow 13.0.0 在验证环境解码合成样本。Pillow 只用于下面的人工复核，运行库和常规测试无需它。四角按左上、右上、左下、右下取样，R/G/B/Y 表示红、绿、蓝、黄。无标记及方向 1 为 RGBY，方向 2 到 8 依次为 GRYB、YBGR、BYRG、RBGY、BRYG、YGBR、GYRB。方向 5 到 8 显示为 16×32，其余为 32×16。损坏方向样本触发解码警告，走原图。三种动画均为 3×2、两帧、先红后蓝。多页 TIFF 为 128×64，灰度分别为 0 和 255。回放同时核对保留的输入和落盘原字节。

```bash
PYTHONPATH=tests python3 -B - <<'PY'
from io import BytesIO
from PIL import Image, ImageOps, ImageSequence
from test_images import ANIMATIONS, oriented_jpeg, two_page_tiff
for tag in (None, *range(1, 9), 0):
    picture = ImageOps.exif_transpose(Image.open(BytesIO(oriented_jpeg(tag))))
    print(tag, picture.size, [picture.getpixel((x, y)) for y in (2, picture.height-3) for x in (2, picture.width-3)])
for ext, raw in {**ANIMATIONS, "tiff": two_page_tiff()}.items():
    print(ext, [f.convert("RGB").getpixel((0, 0)) for f in ImageSequence.Iterator(Image.open(BytesIO(raw)))])
PY
```

## 真实客户端与本机回环端点

[手动脚本](../tests/client_probe.py)每次启动一个真实 CLI，使用独立临时 HOME、工作目录、配置、缓存和占位凭证。模型响应及 MCP 截图服务由本地固定脚本提供，无云端推理。只监听 127.0.0.1，非回环 HTTP 和 HTTPS 代理设为不可用地址。请在允许本机监听的隔离环境运行。退出时自动移除本次临时目录，无需清理用户缓存。请勿发布会话、原始请求、令牌或本机路径。

```bash
python3 -B tests/client_probe.py codex
# 仅在审阅仓库 Hook 与临时配置生成逻辑后执行下列实验组
python3 -B tests/client_probe.py codex --reviewed-codex-hooks
python3 -B tests/client_probe.py claude --mode control
python3 -B tests/client_probe.py claude
python3 -B tests/client_probe.py claude --mode zero
python3 -B tests/client_probe.py claude --mode offload
python3 -B tests/client_probe.py agy --mode control
python3 -B tests/client_probe.py agy
```

统一输入取 [make_png()](../tests/png_samples.py)，1600×180、864,313 字节，普通名 `screen.png`，旁路名 `screen.orig.png`，细节名 `grid.png`。记录的是请求中各图解码后的二进制字节、分辨率字段和本机 HTTP 请求体长度。长度包含客户端封装，会随版本、路径和请求标识变化。不同版本缺少预期工具调用或输出时应标为未验证。

| 真实 CLI 和分组 | 请求中观测到的行为 | 本次末次请求体字节数 |
| --- | --- | ---: |
| Codex 新装未授信 | 连读两次、保留大小和纳秒时间换色后读一次、旁路一次，四张均为 864,313 | 4,652,547 |
| Codex 隔离启用 | 412、412、420、864,313。前两张摘要相同，换图后不同，旁路为原图 | 1,196,954 |
| Claude 无 Hook | Read、MCP、整页各一张 5,430 字节 JPEG | 56,881 |
| Claude 默认 shrink | Read 为 412，MCP 为 5,430，整页被拒绝 | 42,948 |
| Claude 下限为 0 | Read 与 MCP 各 412，整页被拒绝 | 36,260 |
| Claude offload | Read 为 412，MCP 新增文件提示，整页被拒绝 | 35,818 |
| Antigravity 无 Hook | 两次 high，均为 5,395 | 65,057 |
| Antigravity 启用 | 普通图 low、细节图 medium，均为 5,395 | 65,254 |

- Codex 对照只初始化临时配置。实验组显式传入 `--dangerously-bypass-hook-trust`，只在这一进程运行已审阅的临时 Hook，不写入信任设置。冷读生成 1280×144 WebP，暖读复用，换色后出现第二个缓存文件。后续请求仍包含前面出现过的图片。普通 CLI 与 Codex 回放另用干净缓存交叉核对。未统计 Codex 会话数据库的磁盘占用。
- Claude 以同一输入调用内置 Read 和测试 MCP。默认下限按 Hook 实际收到的响应判断。offload 文件为 1600×180 的 5,430 字节 JPEG，与客户端对照一致。临时会话 JSONL 中提取的媒体摘要集合与各组请求一致，未把重复记录视为上传次数。
- Antigravity 的两张同内容图片在临时会话中找到一个 1600×180 JPEG 文件，摘要与请求中的两张一致。改变分辨率字段没有降低这个样本的图片字节数。
- 静态自检仅检查文件，不能证明用户现有客户端信任或执行了 Hook。以上结果只覆盖列出的 CLI 与模拟响应。未测量云端实际网络传输、服务端提示缓存、费用或模型视觉质量，也未验证 Windows 和其他平台的客户端行为。基线未包含 #13，内置生图首次返回、后续生图预览与编辑引用不计入本次结果。

"""手动三端回环核对。只使用临时主目录、合成图片和本机模拟响应，不加入常规 CI。"""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from png_samples import make_png

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from imgskim_core import read_dims_fast  # noqa: E402


def fingerprint(raw):
    return f"{len(raw)} B #{hashlib.sha256(raw).hexdigest()[:8]}"


def media(node):
    """只提取图片长度、短摘要和显式分辨率，不打印请求或凭证。"""
    if isinstance(node, dict):
        for value in node.values():
            yield from media(value)
    elif isinstance(node, list):
        for value in node:
            yield from media(value)
    elif isinstance(node, str):
        if node.startswith("data:image/"):
            node = node.partition(",")[2]
        if node.startswith(("iVBOR", "UklG", "/9j/")):
            yield fingerprint(base64.b64decode(node))
        if node.startswith("MEDIA_RESOLUTION_"):
            yield node


def mcp_server():
    """Claude 通过标准输入输出调用的合成截图工具。"""
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        result = {}
        if message["method"] == "initialize":
            result = dict(
                protocolVersion=message["params"]["protocolVersion"],
                capabilities={"tools": {}},
                serverInfo=dict(name="test", version="1"),
            )
        if message["method"] == "tools/list":
            schema = dict(type="object", properties=dict(fullPage=dict(type="boolean")))
            result = dict(tools=[dict(name="screenshot", description="合成截图", inputSchema=schema)])
        if message["method"] == "tools/call":
            raw = base64.b64encode(make_png()).decode("ascii")
            result = dict(content=[dict(type="image", mimeType="image/png", data=raw)])
        print(json.dumps(dict(jsonrpc="2.0", id=message["id"], result=result)), flush=True)


def event(name, **fields):
    return f"event: {name}\ndata: {json.dumps(dict(fields, type=name))}\n\n"


def codex_response(data, work):
    count = sum(item.get("type") == "function_call_output" for item in data["input"])
    if count == 2:
        source = work / "screen.png"
        stamp = source.stat().st_mtime_ns
        source.write_bytes(make_png(rows=[b"\xf0\x80\x10" * 1600] * 180))
        os.utime(source, ns=(stamp, stamp))
    if count < 4:
        path = work / ("screen.orig.png" if count == 3 else "screen.png")
        item = dict(
            type="function_call",
            name="view_image",
            arguments=json.dumps(dict(path=str(path))),
            call_id=f"call_{count}",
            id=f"fc_{count}",
            status="completed",
        )
    else:
        item = dict(
            type="message",
            role="assistant",
            id="msg_4",
            status="completed",
            content=[dict(type="output_text", text="ok", annotations=[])],
        )
    response = dict(
        id=f"resp_{count}",
        object="response",
        model=data["model"],
        status="completed",
        output=[item],
        usage=dict(input_tokens=1, output_tokens=1, total_tokens=2),
    )
    return (
        event("response.created", response=dict(response, status="in_progress", output=[]))
        + event("response.output_item.added", output_index=0, item=item)
        + event("response.output_item.done", output_index=0, item=item)
        + event("response.completed", response=response)
    )


def claude_response(data, work):
    count = sum(msg["role"] == "assistant" for msg in data["messages"])
    actions = [
        ("Read", dict(file_path=str(work / "screen.png"))),
        ("mcp__test__screenshot", dict(fullPage=False)),
        ("mcp__test__screenshot", dict(fullPage=True)),
    ]
    if count < len(actions):
        name, args = actions[count]
        block = dict(type="tool_use", id=f"toolu_{count}", name=name, input={})
        delta = dict(type="input_json_delta", partial_json=json.dumps(args))
    else:
        block = dict(type="text", text="")
        delta = dict(type="text_delta", text="done")
    msg = dict(
        id=f"msg_{count}",
        type="message",
        role="assistant",
        content=[],
        model=data["model"],
        stop_reason=None,
        stop_sequence=None,
        usage=dict(input_tokens=5, output_tokens=1),
    )
    reason = "tool_use" if count < len(actions) else "end_turn"
    return (
        event("message_start", message=msg)
        + event("content_block_start", index=0, content_block=block)
        + event("content_block_delta", index=0, delta=delta)
        + event("content_block_stop", index=0)
        + event("message_delta", delta=dict(stop_reason=reason, stop_sequence=None), usage=dict(output_tokens=4))
        + event("message_stop")
    )


def agy_response(data, work):
    count = sum("functionResponse" in p for c in data["contents"] for p in c.get("parts", []))
    if count < 2:
        path = work / ("screen.png" if count == 0 else "grid.png")
        part = dict(functionCall=dict(name="read_file", args={"Path": str(path)}))
    else:
        part = dict(text="done")
    result = dict(
        candidates=[dict(content=dict(role="model", parts=[part]), finishReason="STOP")],
        usageMetadata=dict(promptTokenCount=10, candidatesTokenCount=4, totalTokenCount=14),
    )
    return "data: " + json.dumps(result) + "\n\n"


class Endpoint(BaseHTTPRequestHandler):
    work: Path

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size < 16000000:
            return self.send_error(400)
        data = json.loads(self.rfile.read(size))
        route = self.path.partition("?")[0]
        if route.endswith("/responses"):
            response = codex_response(data, self.work)
        elif route.endswith("/messages"):
            messages = str(data["messages"])
            print("落盘提示", "图片已保存至" in messages, "整页拦截", "Blocked inline" in messages)
            response = claude_response(data, self.work)
        elif "streamGenerateContent" in route:
            response = agy_response(data, self.work)
        else:
            return self.send_error(404)
        print("请求体字节", size, "媒体", list(media(data)), flush=True)
        raw = response.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def command(args, home, env, url):
    if args.client == "codex":
        (home / ".codex/config.toml").write_text(
            f'model="gpt-5.4"\nmodel_provider="local_test"\n[model_providers.local_test]\nname="local_test"\nbase_url="{url}/v1"\nwire_api="responses"\n'
        )
        switches = ["--dangerously-bypass-hook-trust"] if args.reviewed_codex_hooks else []
        return ["codex", "exec", "--json", "--skip-git-repo-check", "-s", "read-only", *switches, "读取合成图片"]
    if args.client == "claude":
        env.update(
            ANTHROPIC_BASE_URL=url,
            ANTHROPIC_API_KEY="test-placeholder",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
            ENABLE_TOOL_SEARCH="false",
        )
        if args.mode == "control":
            (home / ".claude/settings.json").write_text("{}")
        elif args.mode == "offload":
            env["IMGSKIM_MCP_MODE"] = "offload"
        elif args.mode == "zero":
            env["IMGSKIM_MCP_MIN_B64"] = "0"
        server = dict(command=sys.executable, args=[str(Path(__file__).resolve()), "--mcp"])
        return [
            "claude",
            "-p",
            "读取合成图片并调用测试工具",
            "--model",
            "claude-sonnet-4-5",
            "--strict-mcp-config",
            "--mcp-config",
            json.dumps(dict(mcpServers=dict(test=server))),
            "--tools",
            "Read",
            "--allowedTools",
            "Read,mcp__test__screenshot",
            "--setting-sources",
            "user",
            "--output-format",
            "json",
        ]
    env.update(GEMINI_API_KEY="test-placeholder", GOOGLE_GEMINI_BASE_URL=url)
    if args.mode == "control":
        (home / ".gemini/config/hooks.json").write_text("{}")
    cfg = home / ".gemini/antigravity-cli"
    cfg.mkdir()
    (cfg / "settings.json").write_text('{"modelProvider":"gemini"}')
    return [
        "agy",
        "--no-server",
        "--model",
        "gemini-api://gemini-2.5-flash",
        "--output-format",
        "stream-json",
        "--print-timeout",
        "15s",
        "-p",
        "读取合成图片 screen.png 和 grid.png",
    ]


def probe(args):
    with tempfile.TemporaryDirectory() as temp, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        home = Path(temp).resolve() / "home"
        work = home.parent / "work"
        home.mkdir()
        work.mkdir()
        Endpoint.work = work
        for name in ("screen.png", "screen.orig.png", "grid.png"):
            (work / name).write_bytes(make_png())
        # 使用白名单环境，阻断支持代理的非回环请求。只使用占位凭证。
        env = dict(
            PATH=os.environ["PATH"],
            HOME=str(home),
            TMPDIR=temp,
            CODEX_HOME=str(home / ".codex"),
            CLAUDE_CONFIG_DIR=str(home / ".claude"),
            IMGSKIM_CACHE_DIR=str(home / "cache"),
            PYTHONDONTWRITEBYTECODE="1",
            LANG="en_US.UTF-8",
            NO_PROXY="127.0.0.1,localhost",
            HTTP_PROXY="http://127.0.0.1:1",
            HTTPS_PROXY="http://127.0.0.1:1",
        )
        subprocess.run(
            [ROOT / "bin/imgskim", "--init", args.client, "--home-dir", str(home)],
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        cmd = command(args, home, env, f"http://127.0.0.1:{server.server_port}")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            result = subprocess.run(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
            if result.returncode:
                raise SystemExit(f"客户端退出码 {result.returncode}")
        finally:
            server.shutdown()
        for path in home.rglob("*"):
            if home / "cache" not in path.parents and home / ".gemini" not in path.parents:
                continue
            if path.suffix in (".jpg", ".jpeg", ".webp", ".png") and path.is_file() and not path.is_symlink():
                print(
                    "缓存" if home / "cache" in path.parents else "客户端媒体",
                    path.suffix,
                    read_dims_fast(path),
                    fingerprint(path.read_bytes()),
                )
        for path in (home / ".claude/projects").rglob("*.jsonl"):
            print(
                "会话中出现的媒体",
                sorted({m for line in path.read_text().splitlines() for m in media(json.loads(line))}),
            )


if __name__ == "__main__":
    if sys.argv[1:] == ["--mcp"]:
        mcp_server()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("client", choices=("codex", "claude", "agy"))
        parser.add_argument("--mode", choices=("default", "control", "zero", "offload"), default="default")
        parser.add_argument(
            "--reviewed-codex-hooks",
            action="store_true",
            help="仅在已核对仓库脚本后，允许本次隔离测试跳过 Codex Hook 信任检查",
        )
        options = parser.parse_args()
        if options.client != "claude" and options.mode in ("zero", "offload"):
            parser.error("zero 和 offload 只用于 Claude")
        if options.client == "codex" and options.mode != "default":
            parser.error("Codex 默认使用未授信配置作为对照")
        probe(options)

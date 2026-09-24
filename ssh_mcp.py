#!/usr/bin/env python3
"""ssh-mcp 板子通道客户端(stdio JSON-RPC, 换行分隔帧) — 供 agent 操作板子。

板子操作标准通道 = opencode 配置的 ssh-mcp(~/.config/opencode/opencode.jsonc):
    npx -y ssh-mcp -- --host=192.168.1.100 --user=root --key=~/.ssh/id_ed25519 --maxChars=0
本脚本封装其 JSON-RPC 调用, 用 run-command 执行远程命令。

用法:
    .venv/bin/python ssh_mcp.py "<远程命令>"

沙箱注意(本 agent 环境):
- ~/.npm 与 ~/.local/share 只读 → npm_config_cache 指 .npm-cache/, XDG_DATA_HOME 指 .xdg-data/
  (均在项目内, 已 gitignore; 板子/opencode 原生环境不需要)
- ssh-mcp 策略: 默认 role=admin, 允许 read-only/safe/destructive 命令;
  su/sudo 归类 privileged → 被拒(POLICY_DENIED); root 用户本身无需 sudo;
  需要以 orangepi 身份写文件时改用 runuser 或跑完 chown。

工具: list-connections / run-command / read-command(只读白名单) /
      open-session / read-session-output / sftp-upload / sftp-download ...
"""

import json
import os
import subprocess
import sys

MCP_CMD = [
    "npx",
    "-y",
    "ssh-mcp",
    "--",
    "--host=192.168.1.100",
    "--user=root",
    "--key=/home/dev/.ssh/id_ed25519",
    "--maxChars=0",
]
# 沙箱中 ~/.npm 与 ~/.local/share 只读: npx 缓存与 ssh-mcp 审计日志指到工作区可写目录
MCP_ENV = {
    **os.environ,
    "npm_config_cache": "/home/dev/douyin-spark/.npm-cache",
    "XDG_DATA_HOME": "/home/dev/douyin-spark/.xdg-data",
}


def send_msg(proc, msg: dict) -> None:
    proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
    proc.stdin.flush()


def read_msg(proc) -> dict:
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("MCP 服务器提前关闭")
    return json.loads(line)


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "date; hostname"
    proc = subprocess.Popen(
        MCP_CMD,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=MCP_ENV,
    )
    try:
        send_msg(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "dsh-ssh-mcp-client", "version": "1.0"},
                },
            },
        )
        init = read_msg(proc)
        assert "result" in init, f"initialize 失败: {init}"
        send_msg(
            proc,
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        )

        send_msg(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "run-command", "arguments": {"command": cmd}},
            },
        )
        resp = read_msg(proc)
        result = resp.get("result", resp)
        if isinstance(result, dict) and "content" in result:
            for block in result["content"]:
                print(block.get("text", ""), end="")
            structured = {k: v for k, v in result.items() if k != "content"}
            if structured:
                print(json.dumps(structured, ensure_ascii=False, indent=2))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception:
        import traceback

        traceback.print_exc()
        try:
            err = proc.stderr.read(2000)
            if err:
                print(f"[mcp-stderr] {err.decode(errors='replace')}", file=sys.stderr)
        except Exception:
            pass
        return 1
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())

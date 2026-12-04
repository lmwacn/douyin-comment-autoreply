import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from typing import Optional

from . import REPLY_INSTRUCTIONS, parse_reply_text


SANDBOX = Path("/usr/bin/sandbox-exec")
DEFAULT_MODEL = "gpt-6-luna"
MACH_O_MAGIC = {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe",
                b"\xca\xfe\xba\xbf", b"\xbe\xba\xfe\xca", b"\xbf\xba\xfe\xca"}


def native_codex():
    command = shutil.which("codex")
    if command is None:
        raise RuntimeError("PATH 中找不到 codex，请先安装并登录")
    entry = Path(command).resolve()
    candidates = [entry]
    if entry.name == "codex.js":
        machine = platform.machine()
        target = "aarch64" if machine == "arm64" else machine
        package = f"@openai/codex-darwin-{machine}"
        binary = Path("vendor", f"{target}-apple-darwin", "bin", "codex")
        npm_root = entry.parent.parent
        candidates = [npm_root / "node_modules" / package / binary,
                      npm_root.parent.parent / package / binary]

    # 直接启动原生可执行文件，避免为 Node 包装器放行额外进程。
    for path in candidates:
        if path.is_file():
            with path.open("rb") as executable:
                if executable.read(4) in MACH_O_MAGIC:
                    return path.resolve()
    raise RuntimeError("找不到可隔离运行的 Codex 原生程序")


def sandbox_profile(executable, runtime):
    return (
        "(version 1)"
        "(allow default)"
        "(deny process-fork)"
        "(deny process-exec)"
        f"(allow process-exec (literal {json.dumps(str(executable), ensure_ascii=False)}))"
        "(deny file-write*)"
        f"(allow file-write* (subpath {json.dumps(str(runtime), ensure_ascii=False)})"
        ' (literal "/dev/null"))'
    )


def parse_reply(stdout: str) -> Optional[str]:
    messages = []
    completed = False
    for line in stdout.splitlines():
        event = json.loads(line)
        kind = event["type"]
        if kind.startswith("item."):
            item = event["item"]
            if item["type"] not in {"reasoning", "agent_message"}:
                raise RuntimeError("Codex 返回了非文本操作，本次回复已拦截")
            if kind == "item.completed" and item["type"] == "agent_message":
                messages.append(item["text"])
        elif kind == "turn.completed":
            completed = True
        elif kind not in {"thread.started", "turn.started"}:
            raise RuntimeError("Codex 未正常完成文本生成")
    if not completed or len(messages) != 1:
        raise RuntimeError("Codex 没有返回唯一的回复")
    return parse_reply_text(messages[0])


class Plugin:
    backend = "codex"

    def __init__(self, model: str = DEFAULT_MODEL):
        if sys.platform != "darwin" or not SANDBOX.is_file():
            raise RuntimeError("Codex 回复插件需要 macOS 进程隔离，自动回复无法启动")
        self.command = native_codex()
        self.model = model
        self.auth_file = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"

    def suggest(self, comment: str, usage=None) -> Optional[str]:
        prompt = REPLY_INSTRUCTIONS + "\n评论：" + json.dumps(comment, ensure_ascii=False)
        with tempfile.TemporaryDirectory(prefix="douyin-reply-") as directory:
            root = Path(directory).resolve()
            runtime = root / "runtime"
            runtime.mkdir()
            workspace = root / "workspace"
            workspace.mkdir()
            if self.auth_file.is_file():
                (runtime / "auth.json").symlink_to(self.auth_file.resolve())
            schema = root / "schema.json"
            schema.write_text(json.dumps({
                "type": "object",
                "properties": {"reply": {"type": ["string", "null"]}},
                "required": ["reply"],
                "additionalProperties": False,
            }), encoding="utf-8")
            # Codex 仅能写临时运行状态；工作目录、用户文件和原始登录文件由系统保护。
            command = [
                str(SANDBOX), "-p", sandbox_profile(self.command, runtime), str(self.command),
                "-a", "never", "exec", "--model", self.model, "--sandbox", "read-only", "--ephemeral",
                "--ignore-user-config", "--skip-git-repo-check", "--disable", "shell_tool",
                "--disable", "unified_exec", "--disable", "shell_snapshot",
                "--disable", "plugins", "--disable", "hooks", "--disable", "apps",
                "--disable", "multi_agent", "--disable", "multi_agent_v2",
                "--disable", "skill_search", "-c", "mcp_servers={}",
                "-c", 'web_search="disabled"', "--output-schema", str(schema), "--json", "-",
            ]
            env = dict(os.environ, CODEX_HOME=str(runtime), TMPDIR=str(runtime))
            env.pop("OPENAI_API_KEY", None)
            result = subprocess.run(
                command, input=prompt, text=True, encoding="utf-8", capture_output=True,
                cwd=workspace, env=env,
                timeout=120,
            )
            if usage is not None:
                for line in result.stdout.splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("type") == "turn.completed":
                        usage.read(event.get("usage"), "input_tokens", "output_tokens")
            if result.returncode:
                raise RuntimeError(f"隔离的 Codex 未生成回复（退出码 {result.returncode}）")
            return parse_reply(result.stdout)

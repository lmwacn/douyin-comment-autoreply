import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from reply_plugins.codex import SANDBOX, parse_reply, sandbox_profile


def events(*items):
    return "\n".join(json.dumps(event) for event in [
        {"type": "turn.started"},
        *({"type": "item.completed", "item": item} for item in items),
        {"type": "turn.completed"},
    ])


class TestCodexIsolation(unittest.TestCase):
    def test_accepts_only_text_or_skip(self):
        for reply in ("谢谢分享", None):
            message = {"type": "agent_message", "text": json.dumps({"reply": reply})}
            self.assertEqual(parse_reply(events(message)), reply)

    def test_rejects_operation_even_when_reply_is_present(self):
        message = {"type": "agent_message", "text": '{"reply":"谢谢"}'}
        for operation in ("command_execution", "file_change", "mcp_tool_call"):
            with self.assertRaisesRegex(RuntimeError, "非文本操作"):
                parse_reply(events({"type": operation}, message))

    @unittest.skipUnless(sys.platform == "darwin" and SANDBOX.is_file(), "需 macOS 隔离")
    def test_os_blocks_subprocess_and_external_writes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            runtime = root / "runtime"
            runtime.mkdir()
            protected = root / "existing.txt"
            protected.write_text("original")
            (runtime / "alias").symlink_to(protected)
            interpreter = Path("/bin/bash").resolve()
            code = """
printf state > "$1/app-state" || exit 1
for target in "$2" "$1/alias" "${2%/*}/new-script"; do
    if printf change > "$target"; then
        exit 2
    fi
done
printf 'writes blocked\\n'
exec /usr/bin/true
"""
            result = subprocess.run(
                [str(SANDBOX), "-p", sandbox_profile(interpreter, runtime), str(interpreter),
                 "-c", code, "sandbox-test", str(runtime), str(protected)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.stdout.strip(), "writes blocked", result.stderr)
            self.assertNotEqual(result.returncode, 0, "external command was allowed")
            self.assertEqual(protected.read_text(), "original")
            self.assertFalse((root / "new-script").exists())


if __name__ == "__main__":
    unittest.main()

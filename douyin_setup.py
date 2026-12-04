import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


RELEASE_URL = "https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli"
INSTALL_GUIDE = f"{RELEASE_URL}/douyin-open-cli-installation-guide.md"


def find_or_install():
    executable = shutil.which("douyin-open-cli")
    if executable:
        return executable

    home = Path.home()
    bin_dir = home / ".local" / "bin"
    installed = bin_dir / "douyin-open-cli"
    if installed.is_file() and os.access(installed, os.X_OK):
        return str(installed)

    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        raise RuntimeError(f"请按官方指南安装抖音 CLI：{INSTALL_GUIDE}")
    if not sys.stdin.isatty():
        raise RuntimeError(f"请在终端启动以安装抖音 CLI，或按官方指南安装：{INSTALL_GUIDE}")

    print(f"将从抖音开放平台下载 CLI，安装到 {bin_dir}。", flush=True)
    if input("输入 y 安装，回车退出 > ").strip().lower() != "y":
        return None

    bundle_dir = home / ".local" / "share" / "douyin-comment-autoreply" / "official-cli"
    env = dict(os.environ)
    for name in ("OPENAI_API_KEY", "MIMO_API_KEY"):
        env.pop(name, None)
    try:
        with TemporaryDirectory(prefix="douyin-cli-install-") as directory:
            installer = Path(directory, "install.sh")
            subprocess.run(
                ["curl", "--fail", "--silent", "--show-error", "--location",
                 "--proto", "=https", "--proto-redir", "=https", "--max-time", "30",
                 "--output", str(installer), f"{RELEASE_URL}/install.sh"],
                check=True, env=env,
            )
            subprocess.run(
                ["/bin/sh", str(installer), "--base-url", RELEASE_URL,
                 "--bin-dir", str(bin_dir), "--skills-dir", str(bundle_dir)],
                check=True, env=env,
            )
        if not installed.is_file() or not os.access(installed, os.X_OK):
            raise RuntimeError("官方安装器执行后未找到可用的抖音 CLI")
        subprocess.run([str(installed), "auth", "login"], check=True, env=env)
    except (OSError, subprocess.CalledProcessError) as error:
        raise RuntimeError(f"抖音 CLI 安装或登录失败，请查看上方输出。官方指南：{INSTALL_GUIDE}") from error
    return str(installed)

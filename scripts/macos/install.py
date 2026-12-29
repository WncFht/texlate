# ruff: noqa: INP001
"""从当前工作树安装本机 Web、CLI 翻译桥和独立窗口。运行前让队列完成。"""

import argparse
import os
import plistlib
import shutil
import subprocess
import time
from pathlib import Path

import httpx
from codex_translate import CODEX, RUNNERS, installed

from texlate.channels.schema import CHANNEL_PRESETS
from texlate.channels.store import ChannelStore
from texlate.core.fs import data_root
from texlate.server.store import ACTIVE_STATUSES

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BIN = REPO / ".venv" / "bin"
PRESET = next(p for p in CHANNEL_PRESETS if p["id"] == "local-agent")


def add_local_channel(root, models):
    """仅在全新数据目录初始化本机渠道，不读取或改写已有配置。"""
    store = ChannelStore(root)
    if store.path.exists():
        print("已有渠道配置，保留原样。需要时可在设置中添加「本机 Agent」。")
        return
    if not models:
        print("未发现可用 CLI，请在设置中配置翻译渠道。")
        return
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    channel = {
        "id": PRESET["id"],
        "name": PRESET["name"],
        "preset": PRESET["id"],
        "protocol": PRESET["protocol"],
        "base_url": PRESET["base_url"],
        "max_concurrency": 5,
        "models": [{"model": m} for m in models],
        "api_key": "local",  # 仅供 TeXlate 建立本机任务，实际登录由各 CLI 管理。
    }
    route = {"channel_id": PRESET["id"], "model": CODEX} if CODEX in models else None
    store.save([channel], route=route)
    if route:
        print("已添加本机渠道，默认使用 Codex。")
    else:
        print("已添加本机渠道。请在设置中选择「本机 Agent」和要使用的模型。")


def launch_agents(home, root):
    """从安装时的工具路径生成本机 plist，不将登录环境或 shell 配置写入。"""
    bins = [
        str(Path(exe).parent)
        for tool in ("codex", "node", "claude", "agy", "babeldoc")
        if (exe := shutil.which(tool))
    ]
    bins.extend(
        [
            str(home / ".local/bin"),
            "/Library/TeX/texbin",
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
    )
    services = {
        "codex": [str(BIN / "python"), str(HERE / "codex_translate.py")],
        "web": [
            str(BIN / "texlate"),
            "web",
            "--host",
            "127.0.0.1",
            "--port",
            "8765",
            "--data-dir",
            str(root),
        ],
    }
    for name, args in services.items():
        label = f"local.texlate.{name}"
        log = str(home / "Library/Logs/TeXlate" / f"{name}.log")
        yield (
            home / "Library/LaunchAgents" / f"{label}.plist",
            {
                "Label": label,
                "ProgramArguments": args,
                "EnvironmentVariables": {
                    "PATH": os.pathsep.join(dict.fromkeys(bins)),
                    "LANG": "en_US.UTF-8",
                },
                "WorkingDirectory": str(REPO),
                "RunAtLoad": True,
                "KeepAlive": {"SuccessfulExit": False},
                "ThrottleInterval": 15,
                "StandardOutPath": log,
                "StandardErrorPath": log,
            },
        )


def reload_agent(path, data):
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{data['Label']}"

    def loaded():
        return (
            subprocess.run(
                ["launchctl", "print", target], capture_output=True, check=False
            ).returncode
            == 0
        )

    if loaded():
        subprocess.run(["launchctl", "bootout", target], check=True)
        # bootout 异步注销旧标签，过早 bootstrap 会返回 I/O error。
        for _ in range(100):
            if not loaded():
                break
            time.sleep(0.1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(data))
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)


def has_work():
    """覆盖安装会替换运行中的 Web 和 CLI 进程。"""
    try:
        with httpx.Client(base_url="http://127.0.0.1:8765", trust_env=False) as web:
            for status in sorted(ACTIVE_STATUSES):
                res = web.get("/api/tasks", params={"status": status, "limit": 1})
                if res.raise_for_status().json()["total"]:
                    return True
    except httpx.ConnectError:
        return False
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅列出部署路径和本机命令，不写文件或启动进程",
    )
    options = parser.parse_args()
    home = Path.home()
    root = data_root().resolve()
    models = [m for m, runner in RUNNERS.items() if installed(runner)]
    agents = list(launch_agents(home, root))
    print("已检测到的 CLI 模型", ", ".join(models))
    print("论文库", root)
    print("应用", home / "Applications/TeXlate.app")
    for path, data in agents:
        print(path, data["ProgramArguments"])
    if options.dry_run:
        return
    if (
        not (BIN / "texlate").is_file()
        or not (REPO / "src/texlate/server/static/index.html").is_file()
    ):
        parser.error("请先在仓库根执行 uv sync --frozen 和 bash scripts/build-web.sh。")
    if has_work():
        parser.error("当前仍有排队或执行中的翻译。请等任务完成后再更新服务。")
    subprocess.run(["bash", str(HERE / "build-app.sh")], check=True)
    add_local_channel(root, models)
    (home / "Library/Logs/TeXlate").mkdir(parents=True, exist_ok=True)
    for path, data in agents:
        reload_agent(path, data)
    print("TeXlate 已安装。打开 http://127.0.0.1:8765/ 或从 Spotlight 启动 TeXlate。")


if __name__ == "__main__":
    main()

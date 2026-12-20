"""为本地单机工作台选择一个可用回环端口。启动成功后再打开浏览器。"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--rules-only", action="store_true")
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()
    os.chdir(ROOT)
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise SystemExit("找不到已编译的页面，请在 frontend 下运行 npm ci 和 npm run build。")
    extras = []
    flags = []
    if not args.rules_only:
        if (
            Path(".codepilot/models/qwen17/model.safetensors").is_file()
            and sys.platform == "darwin"
        ):
            extras += ["--extra", "local"]
            flags += ["--mlx", ".codepilot/models/qwen17"]
        if Path(".codepilot/models/bge/onnx/model_quantized.onnx").is_file():
            extras += ["--extra", "retrieval"]
            flags += ["--encoder", ".codepilot/models/bge"]
    if os.getenv("CODEPILOT_DATABASE_URL"):
        extras += ["--extra", "postgres"]
    interpreter = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    uv = shutil.which("uv")
    if uv:
        subprocess.run(
            [uv, "sync", "--frozen", "--inexact", "--no-dev", "--python", "3.12", *extras],
            check=True,
        )
    elif not interpreter.is_file():
        raise SystemExit("需要 uv 或已安装依赖的 .venv。请参阅 README。")
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 8765))
        except OSError:
            sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    print("正在启动 CodePilot，本地访问 " + address, flush=True)
    with subprocess.Popen(
        [str(interpreter), "-B", "-m", "codepilot", "serve", "--port", str(port), *flags]
    ) as proc:
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    return proc.returncode or 1
                try:
                    with urlopen(address + "/api/health", timeout=0.35) as r:
                        if r.status == 200:
                            break
                except OSError:
                    time.sleep(0.2)
            else:
                raise SystemExit("服务未就绪，请检查终端输出")
            if not args.no_browser:
                webbrowser.open(address)
            print("按 Ctrl+C 结束本地服务。", flush=True)
            return proc.wait()
        except KeyboardInterrupt:
            return 0
        finally:
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    raise SystemExit(main())

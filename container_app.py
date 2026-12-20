"""仅供解压后的发布包在只映射到主机回环地址的容器中运行。"""
from pathlib import Path

from codepilot.api import create_app

app = create_app(Path("/data"))

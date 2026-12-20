"""只在本机写入每次运行独立的 JSON Lines 文件。"""

import json
from pathlib import Path
from threading import Lock
from typing import Any

from .tracing import Sink


def jsonl_sink(directory: Path) -> Sink:
    lock = Lock()

    def write(row: dict[str, Any]) -> None:
        with lock:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = directory / (row["trace_id"] + ".jsonl")
            with path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")

    return write

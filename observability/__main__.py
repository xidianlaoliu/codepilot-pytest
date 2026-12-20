"""python -m observability [运行编号]，只查看本地已有 JSONL，不发请求。"""

import argparse
import json
import re
from pathlib import Path


def render(path: Path) -> str:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    ends = {r["span_id"]: r for r in rows if r["kind"] == "end"}
    depths: dict[str, int] = {}
    lines = [f"run_id={path.stem}"]
    for row in rows:
        sid = row["span_id"]
        if row["kind"] == "start":
            depth = depths[sid] = depths.get(row["parent_id"], -1) + 1
            end = ends.get(sid)
            result = (
                f"{end['status']} {end['duration_ns'] / 1e6:.2f} ms"
                if end
                else "未收尾"
            )
            label = row["name"]
            if "round" in row:
                label += f" round={row['round']}"
            if end and "error_type" in end:
                result += " " + end["error_type"]
            lines.append("  " * depth + label + "  " + result)
        elif row["kind"] == "event":
            fields = " ".join(
                f"{k}={v}"
                for k, v in row.items()
                if k
                not in {
                    "time_ns",
                    "name",
                    "trace_id",
                    "span_id",
                    "parent_id",
                    "kind",
                    "event",
                }
            )
            lines.append(
                "  " * (depths.get(sid, 0) + 1) + "· " + row["event"] + " " + fields
            )
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", nargs="?")
    run_id = parser.parse_args().run_id
    if run_id is not None and not re.fullmatch("[0-9a-f]{32}", run_id):
        parser.error("请输入 32 位小写十六进制运行编号")
    directory = Path(__file__).resolve().parent.parent / ".traces"
    files = [
        p for p in directory.glob((run_id or "*") + ".jsonl") if not p.is_symlink()
    ]
    if not files:
        parser.error("未找到运行记录")
    print(render(max(files, key=lambda p: p.stat().st_mtime_ns)))

"""仅在显式运行时下载固定版本的公开模型，验证每个文件后才移入项目本地缓存。"""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))


def matches(path: Path, info: dict) -> bool:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != info["size"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == info["sha256"]


def ensure(name: str, verify_only: bool) -> None:
    spec = MANIFEST[name]
    root = ROOT / ".codepilot" / "models" / name
    print(name, spec["repo"], spec["revision"])
    for file, info in spec["files"].items():
        target = root / file
        if target.resolve() != target:
            raise SystemExit("拒绝通过链接写入模型目录")
        if matches(target, info):
            continue
        if verify_only:
            raise SystemExit(f"{name}/{file} 缺失或校验失败")
        if target.exists():
            raise SystemExit(f"{file} 已存在且不匹配，请先检查旧版本")
        print(f"获取 {name}/{file} · {info['size']:,} bytes", flush=True)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        url = f"https://huggingface.co/{spec['repo']}/resolve/{spec['revision']}/{file}"
        with NamedTemporaryFile(dir=target.parent, delete=False) as f:
            temp = Path(f.name)
        try:
            with (
                temp.open("wb") as stream,
                httpx.stream("GET", url, follow_redirects=True, timeout=90) as r,
            ):
                r.raise_for_status()
                for chunk in r.iter_bytes(524288):
                    stream.write(chunk)
                    if stream.tell() > info["size"]:
                        raise SystemExit("文件超过预期大小")
            if not matches(temp, info):
                raise SystemExit(f"{file} 下载校验失败")
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
    print(f"{name} 校验完成")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("models", choices=list(MANIFEST), nargs="+")
    p.add_argument("--verify-only", action="store_true")
    args = p.parse_args()
    for model in args.models:
        ensure(model, args.verify_only)

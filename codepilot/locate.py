"""静态 Python 文件定位，只返回候选路径、符号出处与源码摘要，不导入目标模块。"""

from __future__ import annotations

import ast
import hashlib
import io
import os
import re
import sqlite3
import tokenize
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

STOP = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "been",
    "by",
    "can",
    "do",
    "does",
    "did",
    "else",
    "for",
    "from",
    "has",
    "have",
    "how",
    "if",
    "in",
    "into",
    "is",
    "it",
    "not",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "than",
    "then",
    "to",
    "was",
    "were",
    "what",
    "when",
    "while",
    "with",
    "would",
    "you",
    "your",
    "i",
    "my",
    "me",
    "we",
    "our",
    "but",
    "there",
    "should",
    "its",
    "such",
    "like",
    "will",
    "only",
    "here",
    "all",
    "using",
    "used",
    "use",
    "yes",
    "no",
    "def",
    "import",
    "class",
    "return",
    "self",
    "true",
    "false",
    "none",
    "pass",
    "lambda",
    "print",
    "try",
    "except",
    "finally",
    "assert",
    "raise",
    "yield",
    "py",
    "python",
    "src",
    "tests",
    "test",
    "pytest",
    "file",
    "line",
    "lib",
}
IGNORE = {
    "__pycache__",
    "node_modules",
    "site-packages",
    "build",
    "dist",
    "venv",
    "vendor",
    "third_party",
    "target",
}
TOKEN = re.compile(r"[A-Za-z_][A-Za-z_0-9]{1,127}|[\u3400-\u9fff]{2,128}")
MAX_FILE = 1_000_000


def tokens(raw: str) -> list[str]:
    words: list[str] = []
    for term in TOKEN.findall(raw):
        compact = term.strip("_").lower()
        if len(compact) < 2 or compact in STOP:
            continue
        if not term.isascii():
            words.extend(term[i : i + 2] for i in range(len(term) - 1))
            continue
        words.append(compact)
        for part in re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", term).lower().split("_"):
            if len(part) > 1 and part != compact and part not in STOP:
                words.append(part)
    return words


@dataclass(frozen=True)
class Source:
    path: str
    raw: bytes


def files(root: Path) -> Iterator[Source]:
    if not root.is_dir() or root.is_symlink():
        raise ValueError("请选择真实的项目目录")
    root = root.resolve()
    size = 0
    count = 0
    for current, dirs, names in os.walk(root, followlinks=False):
        here = Path(current)
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d not in IGNORE and not (here / d).is_symlink()
        )
        for name in sorted(names):
            p = here / name
            if (
                not name.endswith(".py")
                or name.startswith(".")
                or p.is_symlink()
                or not p.is_file()
            ):
                continue
            length = p.stat().st_size
            if length > MAX_FILE:
                raise ValueError("存在超大 Python 文件，请缩小检索目录")
            count += 1
            size += length
            if count > 3000 or size > 40_000_000:
                raise ValueError("目录超过 3000 个文件或 40 MB，请缩小范围")
            yield Source(p.relative_to(root).as_posix(), p.read_bytes())


def source_text(raw: bytes) -> str:
    if len(raw) > MAX_FILE:
        raise ValueError("单文件超出范围")
    encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    if encoding.lower().replace("_", "-") not in {
        "utf-8",
        "utf8",
        "utf-8-sig",
        "ascii",
        "iso-8859-1",
        "latin-1",
        "gb18030",
        "gbk",
    }:
        raise ValueError("不支持此 Python 源文件编码")
    return raw.decode(encoding)


class FileIndex:
    """一次建立两个内存 FTS5 索引，正文基准与结构化检索共用同一批输入。"""

    def __init__(self, sources: Iterable[Source]):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("create virtual table plain using fts5(path UNINDEXED,body)")
        self.db.execute(
            "create virtual table enriched using fts5(path UNINDEXED,filename,symbols,body)"
        )
        self.symbols: dict[str, list[tuple[str, int]]] = {}
        self.issues: list[str] = []
        self.hashes: dict[str, str] = {}
        for unit in sources:
            if unit.path in self.hashes:
                raise ValueError("重复文件路径")
            text = source_text(unit.raw)
            self.hashes[unit.path] = hashlib.sha256(unit.raw).hexdigest()
            try:
                tree = ast.parse(text)
                names = [
                    (node.name, node.lineno)
                    for node in ast.walk(tree)
                    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                ]
            except (SyntaxError, ValueError, RecursionError):
                names = []
                self.issues.append(unit.path)
            body = " ".join(tokens(text))
            self.symbols[unit.path] = names
            self.db.execute("insert into plain values(?,?)", (unit.path, body))
            self.db.execute(
                "insert into enriched values(?,?,?,?)",
                (
                    unit.path,
                    " ".join(tokens(unit.path)),
                    " ".join(tokens(" ".join(n for n, _ in names))),
                    body,
                ),
            )

    def close(self) -> None:
        self.db.close()

    def rank(self, query: str, *, structured: bool = True, limit: int = 5) -> list[dict]:
        keys = list(dict.fromkeys(tokens(query[:20_000])))[:128]
        if not keys or limit <= 0:
            return []
        match = " OR ".join('"' + k + '"' for k in keys)
        sql = (
            "select path from enriched where enriched match ? order by bm25(enriched,0,6,4,1),path"
            if structured
            else "select path from plain where plain match ? order by bm25(plain,0,1),path"
        )
        rows = self.db.execute(sql + " limit ?", (match, limit))
        output = []
        terms = set(keys)

        def symbol_score(symbol: tuple[str, int]) -> tuple[int, int, int]:
            name, line = symbol
            return (int(name.lower() in terms), len(set(tokens(name)) & terms), -line)

        for (path,) in rows:
            best = max(self.symbols[path], key=symbol_score, default=None)
            entry: dict = {"path": path, "source_sha": self.hashes[path]}
            if best and any(symbol_score(best)[:2]):
                entry.update({"symbol": best[0], "line": best[1]})
            output.append(entry)
        return output

    def rankings(self, query: str) -> dict[str, list[dict]]:
        results = {}
        for group, part in (("body", query), ("title", query.splitlines()[0])):
            for weighted in (True, False):
                key = group + ("_symbols" if weighted else "_plain")
                results[key] = self.rank(part, structured=weighted, limit=len(self.hashes))
        scores: dict[str, float] = {}
        entries: dict[str, dict] = {}
        for label, items in results.items():
            if label.startswith("title") and query == query.splitlines()[0]:
                continue
            for i, item in enumerate(items, 1):
                path = item["path"]
                scores[path] = scores.get(path, 0.0) + 1 / (60 + i)
                entries.setdefault(path, item)
        results["fusion"] = [entries[k] for k in sorted(scores, key=lambda k: (-scores[k], k))]
        return results


def locate(root: Path, query: str, limit: int, *, mode: str = "plain") -> dict:
    if not query.strip():
        raise ValueError("请输入有意义的关键词")
    if mode not in ("plain", "symbols", "fusion", "title"):
        raise ValueError("未知排序方式")
    limit = min(50, max(1, limit))
    with closing(FileIndex(files(root))) as index:
        if mode == "fusion":
            hits = index.rankings(query)["fusion"][:limit]
        else:
            hits = index.rank(
                query.splitlines()[0] if mode == "title" else query,
                structured=mode in ("symbols", "title"),
                limit=limit,
            )
        return {
            "indexed": len(index.hashes),
            "ast_fallback": index.issues,
            "strategy": mode,
            "candidates": hits,
        }

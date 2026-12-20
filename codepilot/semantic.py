"""可选本地语义检索。只装载指定指纹的 ONNX 权重，召回不能签发审批。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .catalog import Rule

MODEL_SHA = "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
VOCAB_FILE_SHA256 = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"


class Encoder:
    def __init__(self, directory: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model = directory / "onnx" / "model_quantized.onnx"
        vocab = directory / "tokenizer.json"
        for path, expected in [(model, MODEL_SHA), (vocab, VOCAB_FILE_SHA256)]:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("模型或词表版本不符")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(model), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self.tokenizer = Tokenizer.from_file(str(vocab))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding()

    def encode(self, texts: list[str]):
        import numpy as np

        batch = self.tokenizer.encode_batch(texts)
        feed = {
            "input_ids": np.array([x.ids for x in batch], dtype=np.int64),
            "attention_mask": np.array([x.attention_mask for x in batch], dtype=np.int64),
            "token_type_ids": np.array([x.type_ids for x in batch], dtype=np.int64),
        }
        cls = self.session.run(None, feed)[0][:, 0]
        return cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-10)

    def query(self, text: str):
        return self.encode(["为这个句子生成表示以用于检索相关文章：" + text])[0]


def fuse(*lists: list[Rule], constant: int = 60) -> list[Rule]:
    scores: dict[str, float] = {}
    lookup = {}
    for items in lists:
        for i, item in enumerate(items, 1):
            lookup[item.ref] = item
            scores[item.ref] = scores.get(item.ref, 0) + 1 / (constant + i)
    return [lookup[ref] for ref in sorted(scores, key=lambda r: (-scores[r], r))]

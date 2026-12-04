"""Pinned CPU MiniLM encoder shared by indexing and query embedding."""

from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
import shutil

from filelock import FileLock
import numpy as np
import onnxruntime as ort

from .chunk import MAX_TOKENS, tokenizer

MODEL = "all-MiniLM-L6-v2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
WEIGHTS_SHA256 = "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452"
DIMENSIONS = 384
MODEL_URL = f"https://huggingface.co/sentence-transformers/{MODEL}/resolve/{REVISION}/onnx/model.onnx"


def model_file(cache: Path) -> Path:
    path = cache / MODEL / REVISION / "model.onnx"
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(path.with_suffix(".lock")):
        if path.is_file() and file_digest(path) == WEIGHTS_SHA256:
            return path
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temp = Path(output.name)
        try:
            with urlopen(MODEL_URL, timeout=90) as response, temp.open("wb") as stream:
                shutil.copyfileobj(response, stream)
            if file_digest(temp) != WEIGHTS_SHA256:
                raise ValueError("MiniLM download failed its SHA-256 check")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return path


def file_digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class InputTooLong(ValueError):
    """The input would be truncated by the local encoder."""


class MiniLM:
    def __init__(self, cache: Path):
        self.tokenizer = tokenizer()
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        self.session = ort.InferenceSession(str(model_file(cache)), sess_options=options,
                                            providers=["CPUExecutionProvider"])

    def encode(self, texts: list[str]) -> np.ndarray:
        tokens = self.tokenizer.encode_batch(texts)
        if any(len(t.ids) > MAX_TOKENS for t in tokens):
            raise InputTooLong("Input exceeds the MiniLM token budget")
        mask = np.asarray([t.attention_mask for t in tokens], dtype=np.int64)
        inputs = {"input_ids": np.asarray([t.ids for t in tokens], dtype=np.int64),
                  "attention_mask": mask,
                  "token_type_ids": np.asarray([t.type_ids for t in tokens], dtype=np.int64)}
        hidden = self.session.run(["last_hidden_state"], inputs)[0]
        weights = mask[:, :, None].astype(np.float32)
        pooled = (hidden * weights).sum(axis=1) / weights.sum(axis=1)
        vectors = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        if vectors.shape != (len(texts), DIMENSIONS) or not np.isfinite(vectors).all():
            raise ValueError("Invalid MiniLM embeddings")
        return vectors

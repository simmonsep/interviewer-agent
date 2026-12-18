"""Deterministic CPU E5 encoding through ONNX Runtime (E2-A1).

The locked model is ``Xenova/multilingual-e5-small@761b726…`` int8, kept in the
private cache (``.private/models/multilingual-e5-small``) and never in the
repository. Encoding is deterministic:

- the E5 prefixes: ``query: `` for a query, ``passage: `` for a question;
- padding to the batch maximum with an attention mask, truncation at 512;
- mean pooling over the mask, then L2 normalization.

The two files are checked against their SHA-256 before use.
"""
import os
from hashlib import sha256
from pathlib import Path

MODEL_DIR_ENV = 'INTERVIEW_E5_MODEL_DIR'
DEFAULT_CACHE = Path(__file__).resolve().parents[4] / '.private' / 'models' / 'multilingual-e5-small'
MAX_LENGTH = 512
PREFIX = {'query': 'query: ', 'passage': 'passage: '}
EXPECTED_SHA256 = {
    'model_quantized.onnx': 'f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193',
    'tokenizer.json': '0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39',
}


class E5Unavailable(RuntimeError):
    """The locked model (or a file matching its hash) is not available locally."""


def model_dir():
    return Path(os.environ.get(MODEL_DIR_ENV) or DEFAULT_CACHE)


def verify(directory):
    """Both files exist and match the locked hashes."""
    directory = Path(directory)
    for name, expected in EXPECTED_SHA256.items():
        path = directory / name
        if not path.is_file():
            raise E5Unavailable(f'missing:{name}')
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise E5Unavailable(f'hash_mismatch:{name}')
    return directory


class E5Encoder:
    """One ONNX session; `encode` returns L2-normalized float32 vectors."""

    def __init__(self, directory=None):
        import onnxruntime as ort
        from tokenizers import Padding, Tokenizer, Truncation

        self.directory = verify(directory or model_dir())
        self.tokenizer = Tokenizer.from_file(str(self.directory / 'tokenizer.json'))
        # tokenizers 1.x exposes the parameters as properties.
        self.tokenizer.truncation = Truncation(max_length=MAX_LENGTH)
        self.tokenizer.padding = Padding(pad_id=0, pad_token='<pad>')
        # tokenizers 1.x encodes through the compiled view.
        self.compiled = self.tokenizer.compile()
        self.session = ort.InferenceSession(str(self.directory / 'model_quantized.onnx'),
                                           providers=['CPUExecutionProvider'])
        self.input_names = {item.name for item in self.session.get_inputs()}

    def encode(self, texts, *, role='passage'):
        import numpy as np

        if role not in PREFIX:
            raise ValueError('unknown_role')
        batch = self.compiled.encode_batch([PREFIX[role] + (text or '') for text in texts])
        # Explicit rectangular padding: the ONNX graph needs rank 2 for every input.
        width = max(len(item.ids) for item in batch)
        width = min(width, MAX_LENGTH)
        ids = np.zeros((len(batch), width), dtype=np.int64)
        mask = np.zeros((len(batch), width), dtype=np.int64)
        for row, item in enumerate(batch):
            length = min(len(item.ids), width)
            ids[row, :length] = item.ids[:length]
            mask[row, :length] = item.attention_mask[:length]
        feed = {'input_ids': ids, 'attention_mask': mask}
        if 'token_type_ids' in self.input_names:
            feed['token_type_ids'] = np.zeros_like(ids)
        hidden = self.session.run(None, feed)[0]
        weights = mask[..., None].astype('float32')
        pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        norms = np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
        return (pooled / norms).astype('float32')

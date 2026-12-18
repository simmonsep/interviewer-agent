"""E2-A1 dense channel: the locked E5 encoder is deterministic and hash-checked."""
import json
import os
from pathlib import Path

import pytest

from interview_agent.evaluation.e5_encoder import (
    E5Encoder, E5Unavailable, EXPECTED_SHA256, PREFIX, model_dir, verify,
)

pytestmark = pytest.mark.skipif(
    not (Path(os.environ.get('INTERVIEW_E5_MODEL_DIR') or
              Path(__file__).resolve().parents[2] / '.private' / 'models' / 'multilingual-e5-small')
          / 'model_quantized.onnx').is_file(),
    reason='locked E5 model not in the private cache')


def test_the_locked_files_are_verified():
    directory = verify(model_dir())
    assert set(EXPECTED_SHA256) == {'model_quantized.onnx', 'tokenizer.json'}
    assert directory.is_dir()


def test_a_missing_or_wrong_file_is_refused(tmp_path):
    with pytest.raises(E5Unavailable, match='missing:model_quantized.onnx'):
        verify(tmp_path)
    (tmp_path / 'model_quantized.onnx').write_bytes(b'not the model')
    (tmp_path / 'tokenizer.json').write_bytes(b'not the tokenizer')
    with pytest.raises(E5Unavailable, match='hash_mismatch:model_quantized.onnx'):
        verify(tmp_path)


def test_encoding_is_deterministic_normalized_and_prefixed():
    import numpy as np

    encoder = E5Encoder()
    first = encoder.encode(['Redis 锁的归属与过期', 'SQL 事务隔离'], role='passage')
    again = encoder.encode(['Redis 锁的归属与过期', 'SQL 事务隔离'], role='passage')
    assert first.shape == (2, first.shape[1])
    assert np.allclose(np.linalg.norm(first, axis=1), 1.0, atol=1e-4)
    assert np.array_equal(first, again)
    query = encoder.encode(['Redis 锁的归属与过期'], role='query')
    assert not np.allclose(query[0], first[0], atol=1e-3)  # the prefix matters
    assert PREFIX == {'query': 'query: ', 'passage': 'passage: '}

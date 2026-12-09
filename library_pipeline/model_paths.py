"""Names and local paths for the default Qwen checkpoints."""
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
EMBEDDING_NAME = 'Qwen3-Embedding-0.6B'
RERANKER_NAME = 'Qwen3-Reranker-0.6B'
QWEN_DIMENSION = 1024
QWEN_CAPACITY = 32768


def models_directory():
    configured = os.environ.get('THEOLOGIA_MODELS_DIR')
    if configured:
        return Path(configured)
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent / 'qwen-models'
    return ROOT / 'models'

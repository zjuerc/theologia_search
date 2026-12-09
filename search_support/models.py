"""Local model snapshot verification and FP32 inference settings."""
import os
from pathlib import Path
from .storage import read, file_hash

PREFIX = '<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
SUFFIX = '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'


def configure(device):
    os.environ['HF_HUB_OFFLINE'] = '1';os.environ['TRANSFORMERS_OFFLINE'] = '1'
    os.environ['TOKENIZERS_PARALLELISM'] = 'false'
    import torch
    torch.manual_seed(20261129)
    torch.set_num_threads(min(8, os.cpu_count() or 1))
    torch.set_float32_matmul_precision('highest')
    selected = ('cuda' if torch.cuda.is_available() else 'cpu') if device == 'auto' else device
    return torch, selected


def verify_snapshot(folder, name, expected_model):
    snapshot = read(folder / name)
    if snapshot['repo_id'] != expected_model: raise ValueError('Unexpected model snapshot')
    if read(folder / 'config.json').get('quantization_config'): raise ValueError('Quantized weights are excluded')
    for filename, metadata in snapshot['files'].items():
        path = (folder / filename).resolve()
        if not path.is_relative_to(folder.resolve()) or file_hash(path) != metadata['sha256']:
            raise ValueError('Model file hash mismatch: '+filename)
    return snapshot


def parameter_types(model):
    return sorted({str(p.dtype) for p in model.parameters() if p.is_floating_point()})

"""Offline FP32 Qwen inference with CPU embedding and GPU/CPU reranking."""
from __future__ import annotations

import atexit
import gc
import os
from pathlib import Path

import numpy as np

try:
    from ..library_pipeline.encoder import QwenEncoder, MODEL as EMBEDDING_MODEL
    from ..library_pipeline.storage import digest, read, writer_lock
    from ..search_support.models import configure, parameter_types, verify_snapshot
except ImportError:
    from library_pipeline.encoder import QwenEncoder, MODEL as EMBEDDING_MODEL
    from library_pipeline.storage import digest, read, writer_lock
    from search_support.models import configure, parameter_types, verify_snapshot

TASK = 'Given a web search query, retrieve relevant passages that answer the query'
PREFIX = '<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
SUFFIX = '<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n'
RERANKER_MODEL = EMBEDDING_MODEL.parent / 'Qwen3-Reranker-0.6B'
RERANKER_REVISION = 'e61197ed45024b0ed8a2d74b80b4d909f1255473'
ROOT = Path(__file__).resolve().parents[1]


def format_pair(query, document):
    return PREFIX + f'<Instruct>: {TASK}\n<Query>: {query}\n<Document>: {document}' + SUFFIX


def reranker_contract():
    return {'reranker': 'Qwen/Qwen3-Reranker-0.6B',
            'reranker_revision': RERANKER_REVISION, 'task': TASK, 'prefix': PREFIX,
            'suffix': SUFFIX, 'dtype': 'float32', 'truncation': False,
            'score': 'sigmoid(yes_logit-no_logit)'}


def model_contract():
    try:
        from ..library_pipeline.encoder import contract
    except ImportError:
        from library_pipeline.encoder import contract
    return {'version': 1, 'embedding': contract(), **reranker_contract()}


def probabilities(logits):
    """Stable sigmoid, once, of the official yes/no logit difference."""
    a = np.asarray(logits, dtype=np.float64)
    if not np.isfinite(a).all():
        raise ValueError('Nonfinite reranker margin')
    result = np.empty_like(a)
    positive = a >= 0
    result[positive] = 1 / (1 + np.exp(-a[positive]))
    exp = np.exp(a[~positive])
    result[~positive] = exp / (1 + exp)
    return result


def select_devices(torch, cpu_only=False):
    return ('cpu', 'cuda' if not cpu_only and torch.cuda.is_available() else 'cpu')


class FullReranker:
    def __init__(self, device='cpu', model=RERANKER_MODEL):
        self.torch, device = configure(device)
        from transformers import AutoModelForCausalLM, AutoTokenizer
        snapshot = verify_snapshot(model, 'reranker_snapshot.json', 'Qwen/Qwen3-Reranker-0.6B')
        if snapshot['revision'] != RERANKER_REVISION:
            raise ValueError('Unexpected Qwen reranker revision')
        self.tokenizer = AutoTokenizer.from_pretrained(str(model), local_files_only=True, padding_side='left')
        self.model = AutoModelForCausalLM.from_pretrained(str(model), local_files_only=True,
                    dtype=self.torch.float32, attn_implementation='sdpa').to(device).eval()
        self.model.config.use_cache = False
        if parameter_types(self.model) != ['torch.float32']:
            raise ValueError('Reranker parameters must be FP32')
        self.capacity = int(self.model.config.max_position_embeddings)
        self.yes = self.tokenizer.convert_tokens_to_ids('yes')
        self.no = self.tokenizer.convert_tokens_to_ids('no')
        if self.yes == self.no or self.tokenizer.unk_token_id in (self.yes, self.no):
            raise ValueError('Invalid reranker yes/no tokens')
        self.calls = []

    def tokenize(self, pairs):
        encoded = []
        for query, document in pairs:
            if not query.strip() or not document.strip():
                raise ValueError('A nonempty query and complete evidence text are required')
            ids = self.tokenizer(format_pair(query, document), truncation=False, add_special_tokens=False)['input_ids']
            if len(ids) > self.capacity:
                raise ValueError(f'Query and passage exceed the Qwen {self.capacity}-token context; shorten the query. No text was truncated.')
            encoded.append(ids)
        return encoded

    def infer(self, encoded):
        data = self.tokenizer.pad({'input_ids': encoded}, padding=True, return_tensors='pt')
        if data['input_ids'].dtype != self.torch.int64:
            raise ValueError('Qwen token IDs must be int64')
        data = {k: v.to(self.model.device) for k, v in data.items()}
        try:
            with self.torch.inference_mode(), self.torch.autocast(device_type=self.model.device.type, enabled=False):
                logits = self.model(**data, use_cache=False, logits_to_keep=1).logits[:, -1].float()
                values = (logits[:, self.yes] - logits[:, self.no]).cpu().numpy().copy()
            if not np.isfinite(values).all():
                raise ValueError('Nonfinite reranker output')
            self.calls.append({'device': str(self.model.device), 'pairs': len(encoded),
                               'max_tokens': max(map(len, encoded)), 'parameters': 'float32',
                               'output': 'float32', 'token_ids': 'int64', 'autocast': False})
            return values
        finally:
            del data
            if self.model.device.type == 'cuda':
                self.torch.cuda.empty_cache()

    def close(self):
        device=self.model.device.type
        del self.model
        gc.collect()
        if device=='cuda':
            self.torch.cuda.empty_cache()


class QwenRuntime:
    """Lazy models. A process retaining the GPU owns a lease until it closes."""
    def __init__(self, cpu_only=None, *, reranker_model=None):
        import torch
        self.torch = torch
        if cpu_only is None:
            cpu_only = os.environ.get('THEOLOGIA_QWEN_CPU_ONLY') == '1'
        self.embedding_device, self.reranking_device = select_devices(torch, cpu_only)
        self.encoder = self.reranker = self.cpu_reranker = None
        self.lease = None
        self.reranker_model = reranker_model
        self.fallbacks = []
        atexit.register(self.close)

    def encode(self, query):
        if self.encoder is None:
            self.encoder = QwenEncoder(device='cpu')
        return self.encoder.encode([query], query=True)[0]

    def _load_reranker(self, device):
        model = getattr(self, 'reranker_model', None)
        return FullReranker(device) if model is None else FullReranker(device, model=model)

    def _reranker(self):
        if self.reranker is None:
            if self.reranking_device == 'cuda':
                self.lease = writer_lock(ROOT / 'generated/qwen_search/gpu.lock')
                try:
                    self.lease.__enter__()
                except RuntimeError:
                    self.lease = None
                    self.reranking_device = 'cpu'
                    self.fallbacks.append({'reason': 'GPU belongs to another search process', 'device': 'cpu'})
            allocation_failed = False
            try:
                self.reranker = self._load_reranker(self.reranking_device)
            except self.torch.OutOfMemoryError:
                if self.reranking_device != 'cuda':
                    raise
                if self.lease:
                    self.lease.__exit__(None, None, None)
                    self.lease = None
                self.reranking_device = 'cpu'
                self.fallbacks.append({'reason': 'GPU cannot allocate the reranker', 'device': 'cpu'})
                allocation_failed = True
            except Exception:
                if self.lease:
                    self.lease.__exit__(None, None, None)
                    self.lease = None
                raise
            if allocation_failed:
                gc.collect()
                self.torch.cuda.empty_cache()
                self.reranker = self._load_reranker('cpu')
        return self.reranker

    def score_many(self, pairs, maximum=4, token_budget=3072):
        if not pairs:
            return []
        reranker = self._reranker()
        encoded = reranker.tokenize(pairs)
        output = [None] * len(pairs)
        order = sorted(range(len(pairs)), key=lambda i: (len(encoded[i]), i))
        torch = reranker.torch

        def run(indices):
            # Preserve full pairs. Long FP32 attention belongs on CPU on a 4 GB GPU.
            cpu = reranker.model.device.type == 'cuda' and max(len(encoded[i]) for i in indices) > 2048
            try:
                if cpu:
                    if self.cpu_reranker is None:
                        self.cpu_reranker = self._load_reranker('cpu')
                    values = self.cpu_reranker.infer([encoded[i] for i in indices])
                    self.fallbacks.append({'reason': 'long intact pair', 'pairs': len(indices)})
                else:
                    values = reranker.infer([encoded[i] for i in indices])
            except torch.OutOfMemoryError:
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                if len(indices) > 1:
                    split = len(indices) // 2
                    run(indices[:split]); run(indices[split:])
                    return
                if reranker.model.device.type != 'cuda' or cpu:
                    raise
                if self.cpu_reranker is None:
                    self.cpu_reranker = self._load_reranker('cpu')
                values = self.cpu_reranker.infer([encoded[i] for i in indices])
                self.fallbacks.append({'reason': 'single-pair GPU OOM', 'pairs': 1})
            for i, v in zip(indices, values):
                output[i] = float(v)

        pending = []
        longest = 0
        for i in order:
            n = max(longest, len(encoded[i]))
            if pending and (len(pending) >= maximum or n * (len(pending) + 1) > token_budget):
                run(pending); pending = []; longest = 0
            pending.append(i); longest = max(longest, len(encoded[i]))
        if pending:
            run(pending)
        return output

    def audit(self):
        import importlib.metadata
        import psutil
        memory=psutil.Process().memory_info()
        gpu={}
        if self.reranker and self.reranker.model.device.type=='cuda':
            gpu={'peak_allocated_bytes':int(self.reranker.torch.cuda.max_memory_allocated()),
                 'peak_reserved_bytes':int(self.reranker.torch.cuda.max_memory_reserved())}
        return {'policy': {'embedding': 'cpu', 'reranking': self.reranking_device},
                'versions':{name:importlib.metadata.version(name) for name in ('torch','transformers','numpy')},
                'memory':{'rss_bytes':memory.rss,'peak_working_set_bytes':getattr(memory,'peak_wset',None),'gpu':gpu},
                'embedding': self.encoder.audit() if self.encoder else None,
                'reranking': self.reranker.calls if self.reranker else [],
                'cpu_fallback': self.cpu_reranker.calls if self.cpu_reranker else [],
                'fallbacks': self.fallbacks}

    def close(self):
        for name in ('encoder', 'reranker', 'cpu_reranker'):
            model = getattr(self, name, None)
            if model:
                model.close(); setattr(self, name, None)
        if self.lease:
            self.lease.__exit__(None, None, None)
            self.lease = None

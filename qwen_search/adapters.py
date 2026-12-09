"""Offline inference adapters. Search consumes vectors and scalar scores."""
import gc
import os
import numpy as np

try:
    from ..library_pipeline.encoder import checked_vectors
    from ..library_pipeline.storage import ROOT, writer_lock
    from ..search_support.models import configure, parameter_types
except ImportError:
    from library_pipeline.encoder import checked_vectors
    from library_pipeline.storage import ROOT, writer_lock
    from search_support.models import configure, parameter_types
from .runtime import QwenRuntime


def check_length(tokenizer, texts, max_tokens, pairs=None):
    if not texts or any(not text.strip() for text in texts):
        raise ValueError('A nonempty full model input is required')
    lengths = tokenizer(texts, text_pair=pairs, add_special_tokens=True, truncation=False)['input_ids']
    if any(len(ids) > max_tokens for ids in lengths):
        raise ValueError(f'Full input exceeds the selected model context ({max_tokens} tokens)')


class SentenceEncoder:
    def __init__(self, spec, device):
        self.torch, device = configure(device)
        from sentence_transformers import SentenceTransformer
        self.spec = spec
        self.model = SentenceTransformer(str(spec.path), device=device, local_files_only=True,
                                         trust_remote_code=False,
                                         model_kwargs={'dtype': self.torch.float32, 'use_safetensors': True})
        self.capacity = min(spec.max_tokens, self.model.max_seq_length)
        self.calls = 0
        if self.model.get_embedding_dimension() != spec.dimension:
            raise ValueError('Declared embedding dimension differs from the loaded model')
        if parameter_types(self.model) != ['torch.float32']:
            raise ValueError('FP32 embedding parameters required')

    def encode(self, texts, query=False):
        prompt = self.spec.query_prompt if query else self.spec.passage_prompt
        check_length(self.model.tokenizer, [prompt + t for t in texts], self.capacity)
        encode = self.model.encode_query if query else self.model.encode_document
        with self.torch.autocast(device_type=self.model.device.type, enabled=False):
            values = encode(texts, prompt=prompt, normalize_embeddings=True, show_progress_bar=False)
        self.calls += len(texts)
        return checked_vectors(values, len(texts), self.spec.dimension)

    def audit(self):
        return {'device': self.model.device.type, 'parameters': 'float32',
                'outputs': 'float32', 'calls': self.calls, 'model': self.spec.model}

    def close(self):
        device = self.model.device.type
        del self.model
        gc.collect()
        if device == 'cuda':
            self.torch.cuda.empty_cache()


class CrossEncoderReranker:
    def __init__(self, spec, device):
        self.torch, device = configure(device)
        from sentence_transformers import CrossEncoder
        self.spec = spec
        self.model = CrossEncoder(str(spec.path), device=device, local_files_only=True,
                                  trust_remote_code=False, max_length=spec.max_tokens,
                                  model_kwargs={'dtype': self.torch.float32, 'use_safetensors': True},
                                  activation_fn=self.torch.nn.Identity())
        if self.model.num_labels != 1 or parameter_types(self.model) != ['torch.float32']:
            raise ValueError('CrossEncoder requires a single FP32 relevance logit')
        self.capacity = min(spec.max_tokens, self.model.max_length,
                            getattr(self.model.config, 'max_position_embeddings', spec.max_tokens))

    def score(self, pairs):
        queries, documents = map(list, zip(*pairs))
        if any(not document.strip() for document in documents):
            raise ValueError('A nonempty full model input is required')
        prompted = [self.spec.query_prompt + query for query in queries]
        check_length(self.model.tokenizer, prompted, self.capacity, documents)
        with self.torch.autocast(device_type=self.model.device.type, enabled=False):
            values = np.asarray(self.model.predict(list(zip(prompted, documents)), prompt='',
                                                  batch_size=2, show_progress_bar=False))
        if values.shape != (len(pairs),) or not np.isfinite(values).all():
            raise ValueError('Invalid CrossEncoder scalar scores')
        return values.tolist()


class ProfileRuntime:
    def __init__(self, profile):
        self.profile = profile
        self.encoder = None
        self.reranker = None
        self.lease = None
        self.cpu_only = (os.environ.get('THEOLOGIA_CPU_ONLY') == '1'
                         or os.environ.get('THEOLOGIA_QWEN_CPU_ONLY') == '1')
        self.calls = 0

    def encode(self, query):
        if self.encoder is None:
            self.encoder = self.profile.embedding.open_encoder('cpu')
        return self.encoder.encode([query], query=True)[0]

    def _cross_encoder(self, prefer_gpu):
        torch, device = configure('auto' if prefer_gpu else 'cpu')
        if device == 'cuda':
            lease = writer_lock(ROOT / 'generated/qwen_search/gpu.lock')
            try:
                lease.__enter__()
                self.lease = lease
            except RuntimeError:
                device = 'cpu'
        try:
            return CrossEncoderReranker(self.profile.reranker, device)
        except torch.OutOfMemoryError:
            if device != 'cuda':
                raise
            self._release_gpu(torch)
        except BaseException:
            if self.lease:
                self._release_gpu(torch)
            raise
        return CrossEncoderReranker(self.profile.reranker, 'cpu')

    def _release_gpu(self, torch):
        self.reranker = None
        gc.collect()
        torch.cuda.empty_cache()
        if self.lease:
            self.lease.__exit__(None, None, None)
            self.lease = None

    def score_many(self, pairs):
        if not pairs:
            return []
        spec = self.profile.reranker
        if spec.adapter == 'qwen':
            if self.reranker is None:
                self.reranker = QwenRuntime(self.cpu_only, reranker_model=spec.path)
            return self.reranker.score_many(pairs)
        if self.reranker is None:
            self.reranker = self._cross_encoder(not self.cpu_only)
        torch = self.reranker.torch
        try:
            values = self.reranker.score(pairs)
        except torch.OutOfMemoryError:
            if self.reranker.model.device.type != 'cuda':
                raise
            values = None
        if values is None:
            self._release_gpu(torch)
            self.reranker = self._cross_encoder(False)
            values = self.reranker.score(pairs)
        self.calls += len(values)
        return values

    def audit(self):
        return {'embedding': self.encoder.audit() if self.encoder else None,
                'reranking': self.reranker.audit() if isinstance(self.reranker, QwenRuntime)
                else {'pairs_scored': self.calls,
                      'device': self.reranker.model.device.type if self.reranker else None}}

    def close(self):
        if self.encoder:
            self.encoder.close()
            self.encoder = None
        if isinstance(self.reranker, QwenRuntime):
            self.reranker.close()
            self.reranker = None
        elif self.lease:
            self._release_gpu(self.reranker.torch)
        else:
            self.reranker = None

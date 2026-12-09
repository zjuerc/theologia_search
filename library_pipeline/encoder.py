"""Pinned, offline, full-input FP32 Qwen document/query encoding."""
import gc
import os
from pathlib import Path
import numpy as np
from .storage import digest, file_hash, read
from .model_paths import EMBEDDING_NAME, QWEN_CAPACITY, QWEN_DIMENSION, models_directory

MODELS_DIR = models_directory()
MODEL = MODELS_DIR / EMBEDDING_NAME
REVISION = '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
DIMENSION = QWEN_DIMENSION
CAPACITY = QWEN_CAPACITY
GPU_LIMIT = 2048
TOKEN_BUDGET = 4096


def contract(model=MODEL):
    snapshot = read(Path(model)/'embedding_snapshot.json')
    if snapshot['revision'] != REVISION or snapshot['repo_id']!='Qwen/Qwen3-Embedding-0.6B':
        raise ValueError('Unapproved embedding snapshot')
    return {'model':snapshot['repo_id'],'revision':REVISION,'dimension':DIMENSION,
            'snapshot_manifest_sha256':file_hash(Path(model)/'embedding_snapshot.json'),
            'checkpoint_storage_dtype':snapshot.get('checkpoint_dtype'),
            'parameter_dtype':'float32','output_dtype':'float32','token_dtype':'int64',
            'autocast':False,'pooling':'last real token with left padding',
            'normalization':'L2','document_prompt':'','truncation':False,
            'query_prompt':read(Path(model)/'config_sentence_transformers.json')['prompts']['query']}


def tokenizer(model=MODEL):
    import os
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TOKENIZERS_PARALLELISM']='false'
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(str(model),local_files_only=True,padding_side='left')


def checked_vectors(values, count, dimension=DIMENSION):
    values = np.asarray(values)
    if values.dtype!=np.float32 or values.shape!=(count,dimension) or not np.isfinite(values).all():
        raise ValueError('Invalid FP32 embedding shape/values')
    if count and np.max(np.abs(np.linalg.norm(values,axis=1)-1))>1e-5:
        raise ValueError('Embeddings must be L2-normalized')
    return values


class QwenEncoder:
    def __init__(self, device='auto', model=MODEL):
        try:
            from ..search_support.models import configure, parameter_types, verify_snapshot
        except ImportError:
            from search_support.models import configure, parameter_types, verify_snapshot
        self.torch, selected=configure(device)
        self.contract=contract(model)
        self.snapshot=verify_snapshot(Path(model),'embedding_snapshot.json',self.contract['model'])
        self.tokenizer=tokenizer(model)
        from transformers import AutoModel
        self.model=AutoModel.from_pretrained(str(model),local_files_only=True,
            dtype=self.torch.float32,attn_implementation='sdpa').to(selected).eval()
        self.model.config.use_cache=False
        if parameter_types(self.model)!=['torch.float32']:
            raise ValueError('FP32 parameters required')
        self.calls=0

    def encode(self, texts, query=False):
        if not texts or any(not t.strip() for t in texts):
            raise ValueError('Empty embedding input')
        prompt=self.contract['query_prompt'] if query else ''
        encoded=self.tokenizer([prompt+t for t in texts],truncation=False,add_special_tokens=True)['input_ids']
        if any(len(t)>CAPACITY for t in encoded):
            raise ValueError('Full input exceeds Qwen capacity; no text was truncated')
        data=self.tokenizer.pad({'input_ids':encoded},padding=True,return_tensors='pt')
        if data['input_ids'].dtype!=self.torch.int64:
            raise ValueError('Token IDs must be integer int64')
        data={k:v.to(self.model.device) for k,v in data.items()}
        with self.torch.inference_mode(),self.torch.autocast(device_type=self.model.device.type,enabled=False):
            value=self.model(**data,use_cache=False).last_hidden_state[:,-1].float()
            value=self.torch.nn.functional.normalize(value,p=2,dim=1)
            result=value.cpu().numpy().copy()
        del data,value
        if self.model.device.type=='cuda':
            self.torch.cuda.empty_cache()
        self.calls+=len(texts)
        return checked_vectors(result,len(texts))

    def audit(self):
        return {'device':str(self.model.device),'parameters':'float32','outputs':'float32',
                'token_ids':'int64','autocast':False,'calls':self.calls,'revision':REVISION}

    def close(self):
        device=self.model.device.type
        del self.model
        gc.collect()
        if device=='cuda':self.torch.cuda.empty_cache()


def batches(rows, maximum=8):
    """Length-sorted, bounded batches; an individual long passage remains intact."""
    pending=[];longest=0
    for row in rows:
        n=max(longest,row['tokens'])
        if pending and (len(pending)>=maximum or n*(len(pending)+1)>TOKEN_BUDGET):
            yield pending;pending=[];longest=0
        pending.append(row);longest=max(longest,row['tokens'])
    if pending:yield pending

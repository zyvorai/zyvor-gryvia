"""Versioned identity for inference cache blocks; not a tensor transport."""
import hashlib
import json
import re

def key(*, model_revision, tokenizer_revision, layout, dtype, tokens, parent=None, adapter_revision=None, shard=0):
    for value in (model_revision,tokenizer_revision,layout,dtype):
        if not isinstance(value,str) or not 0<len(value)<=512:raise ValueError("invalid identity")
    if parent is not None and (not isinstance(parent,str) or not re.fullmatch("[0-9a-f]{64}",parent)):raise ValueError("invalid parent")
    if adapter_revision is not None and (not isinstance(adapter_revision,str) or not 0<len(adapter_revision)<=512):raise ValueError("invalid adapter")
    if type(shard) is not int or not 0<=shard<65536:raise ValueError("invalid shard")
    if not isinstance(tokens,(list,tuple)) or not 1<=len(tokens)<=65536 or any(type(t) is not int or not 0<=t<2**32 for t in tokens):raise ValueError("invalid tokens")
    payload=[1,model_revision,tokenizer_revision,layout,dtype,parent,adapter_revision,shard,list(tokens)]
    return hashlib.sha256(json.dumps(payload,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()

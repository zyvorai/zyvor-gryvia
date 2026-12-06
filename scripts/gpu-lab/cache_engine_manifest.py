"""Engine-neutral KV compatibility contract; not a native engine connector."""
import hashlib,json
def fingerprint(engine,revision,model,layout,dtype,block_size,parallelism):
    fields=(engine,revision,model,layout,dtype)
    if engine not in ("vllm","sglang","tensorrt-llm") or any(not isinstance(x,str) or not x or len(x)>512 for x in fields):raise ValueError("invalid engine metadata")
    if any(type(x) is not int or not 1<=x<=1048576 for x in (block_size,parallelism)):raise ValueError("invalid dimensions")
    return hashlib.sha256(json.dumps([*fields,block_size,parallelism],separators=(",",":")).encode()).hexdigest()

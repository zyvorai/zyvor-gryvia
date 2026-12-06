"""Model tensor state checkpoint, not live GPU execution capture."""
import json
import struct
from cache_torch import export_tensor,import_tensor
from cache_tensor import pack,unpack
def save_state(state,store):
    if not isinstance(state,dict) or not 1<=len(state)<=4096:raise ValueError("invalid state")
    entries={}
    for name,tensor in state.items():
        if not isinstance(name,str) or not 1<=len(name)<=512:raise ValueError("invalid name")
        dtype,shape,data=export_tensor(tensor)
        entries[name]=store.save(pack(dtype,shape,data))
    return store.save(json.dumps({"version":1,"entries":entries},sort_keys=True).encode())
def load_state(digest,store,device="cpu",max_bytes=268435456):
    spec=json.loads(store.load(digest))
    if spec.get("version")!=1 or not isinstance(spec.get("entries"),dict) or not 1<=len(spec["entries"])<=4096:raise ValueError("invalid manifest")
    result={};total=0
    for name,key in spec["entries"].items():
        payload=store.load(key);total+=len(payload)
        if total>max_bytes:raise MemoryError("checkpoint budget exceeded")
        meta,data=unpack(payload)
        result[name]=import_tensor(meta["dtype"],meta["shape"],data,device=device)
    return result

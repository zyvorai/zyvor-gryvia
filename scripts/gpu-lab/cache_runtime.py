"""Runtime-neutral tensor cache adapter with caller-owned identity index."""
import hashlib
from cache_tensor import pack,unpack
from cache_model_key import key

class RuntimeCache:
    def __init__(self,cluster,index):
        self.cluster=cluster
        self.index=index
    def put(self,identity,dtype,shape,data):
        if identity.get("dtype")!=dtype:raise ValueError("dtype mismatch")
        k=key(**identity)
        payload=pack(dtype,shape,data)
        digest=hashlib.sha256(payload).hexdigest()
        result=self.cluster.put(payload)
        if result.get("quorum_met"):self.index[k]=digest
        return result
    def get(self,identity,health,now,expected_shape):
        digest=self.index.get(key(**identity))
        if digest is None:return None
        payload=self.cluster.get(digest,health,now)
        if payload is None:return None
        if hashlib.sha256(payload).hexdigest()!=digest:raise ValueError("digest mismatch")
        meta,data=unpack(payload)
        if meta["dtype"]!=identity["dtype"] or meta["shape"]!=list(expected_shape):raise ValueError("incompatible tensor")
        return data

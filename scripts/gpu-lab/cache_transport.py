"""Transport contract and verified HTTPS fallback."""
import hashlib
from cache_failover import retrieve
from cache_replication import replicate

class HTTPS:
    def __init__(self,peers,quorum):
        self.peers=list(peers);self.quorum=quorum
    def put(self,data):
        return replicate(data,self.peers,self.quorum)
    def get(self,digest):
        data=retrieve(digest,self.peers)
        if data is not None and hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError("transport integrity failure")
        return data

def select(transports,preferred=("rdma","https")):
    for name in preferred:
        candidate=transports.get(name)
        if candidate is not None and candidate[0] is True:return candidate[1]
    raise RuntimeError("no verified transport")

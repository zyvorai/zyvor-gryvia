"""Explicit cluster client; tenant credentials are supplied by trusted configuration."""
import hashlib
from cache_routing import replicas,read_order
from cache_replication import replicate
from cache_failover import retrieve

class ClusterCache:
    def __init__(self,tenant,peers,replication_factor,quorum):
        if not isinstance(tenant,str) or not tenant or not 1<=quorum<=replication_factor<=len(peers)<=16:
            raise ValueError("invalid cluster configuration")
        self.tenant=tenant
        self.peers=dict(peers)
        self.factor=replication_factor
        self.quorum=quorum
    def assigned(self,digest):
        return replicas(self.tenant,digest,list(self.peers),self.factor)
    def put(self,data,**kwargs):
        digest=hashlib.sha256(data).hexdigest()
        peers=[(p,self.peers[p]) for p in self.assigned(digest)]
        return replicate(data,peers,self.quorum,**kwargs)
    def get(self,digest,health,now,**kwargs):
        assigned=self.assigned(digest)
        order=read_order(assigned,health,now)
        return retrieve(digest,[(p,self.peers[p]) for p in order],**kwargs)

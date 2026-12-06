"""Stable replica placement and health-aware read ordering."""
import hashlib
import math

def replicas(tenant, digest, peers, count):
    if not isinstance(tenant,str) or not tenant or not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid cache identity")
    if any(not isinstance(p,str) or not p for p in peers) or len(set(peers))!=len(peers) or type(count) is not int or not 1<=count<=len(peers):
        raise ValueError("invalid peers or replica count")
    def score(peer):
        fields=[tenant,digest,peer]
        return hashlib.sha256(b"".join(len(x.encode()).to_bytes(4,"big")+x.encode() for x in fields)).digest()
    return sorted(peers,key=lambda p:(score(p),p),reverse=True)[:count]

def read_order(assigned, health, now, max_age=30):
    if not math.isfinite(now) or not math.isfinite(max_age) or max_age<=0:
        raise ValueError("invalid clock")
    def rank(peer):
        h=health.get(peer,{})
        ts=h.get("timestamp")
        latency=h.get("latency_ms")
        if type(ts) not in (int,float) or not math.isfinite(ts) or not 0<=now-ts<=max_age:
            return (1,0)
        if h.get("healthy") is False:return (2,0)
        if h.get("healthy") is True and type(latency) in (int,float) and math.isfinite(latency) and latency>=0:
            return (0,latency)
        return (1,0)
    return sorted(assigned,key=rank)

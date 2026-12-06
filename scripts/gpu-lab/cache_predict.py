"""Bounded transition-frequency predictor for cache identities."""
from collections import OrderedDict,Counter

class Predictor:
    def __init__(self,max_keys=1024,max_successors=16):
        if not 1<=max_keys<=65536 or not 1<=max_successors<=128:raise ValueError("invalid bounds")
        self.max_keys=max_keys;self.max_successors=max_successors
        self.edges=OrderedDict()
    def observe(self,previous,current):
        if not all(isinstance(k,str) and 0<len(k)<=256 for k in (previous,current)):raise ValueError("invalid key")
        counts=self.edges.setdefault(previous,Counter())
        self.edges.move_to_end(previous)
        if current not in counts and len(counts)>=self.max_successors:
            del counts[min(counts,key=lambda k:(counts[k],k))]
        counts[current]=min(counts[current]+1,2**31-1)
        while len(self.edges)>self.max_keys:self.edges.popitem(last=False)
    def predict(self,key,limit=4):
        if not 1<=limit<=128:raise ValueError("invalid limit")
        return [k for k,_ in sorted(self.edges.get(key,{}).items(),key=lambda kv:(-kv[1],kv[0]))[:limit]]

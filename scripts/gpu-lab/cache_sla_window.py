"""Bounded rolling SLA accounting."""
from collections import deque
import math
class Window:
    def __init__(self,size=1000):
        if type(size) is not int or not 1<=size<=100000:raise ValueError("invalid size")
        self.samples=deque(maxlen=size)
    def observe(self,success,latency):
        if type(success) is not bool or not math.isfinite(latency) or latency<0:raise ValueError("invalid sample")
        self.samples.append((success,latency))
    def report(self,target,availability):
        if not math.isfinite(target) or target<=0 or not 0<=availability<=1:raise ValueError("invalid target")
        if not self.samples:return {"samples":0,"violation":None}
        n=len(self.samples);rate=sum(s for s,_ in self.samples)/n
        p95=sorted(v for _,v in self.samples)[math.ceil(n*.95)-1]
        return {"samples":n,"availability":rate,"p95":p95,"violation":rate<availability or p95>target}

"""Bounded deadline-aware priority queue with token-budget batching."""
import time
from threading import RLock
class Queue:
    def __init__(self,capacity=4096,clock=time.monotonic):
        if not 1<=capacity<=65536:raise ValueError("invalid capacity")
        self.capacity=capacity;self.clock=clock;self.items={};self.seq=0;self.lock=RLock()
    def _purge(self):
        now=self.clock()
        for k in list(self.items):
            if self.items[k][2]<=now:del self.items[k]
    def submit(self,key,model,tokens,priority,deadline):
        if not all(isinstance(x,str) and 0<len(x)<=256 for x in (key,model)) or type(tokens) is not int or not 1<=tokens<=1048576 or type(priority) is not int or not 0<=priority<=100:raise ValueError("invalid request")
        import math
        if not math.isfinite(deadline):raise ValueError("invalid deadline")
        with self.lock:
            self._purge()
            if deadline<=self.clock() or key in self.items:raise ValueError("expired or duplicate")
            if len(self.items)>=self.capacity:raise OverflowError("queue full")
            self.seq+=1;self.items[key]=(model,tokens,deadline,priority,self.seq)
    def batch(self,model,max_tokens,max_requests):
        if type(max_tokens) is not int or type(max_requests) is not int or min(max_tokens,max_requests)<1:raise ValueError("invalid budget")
        with self.lock:
            self._purge();out=[];used=0
            for k,v in sorted(self.items.items(),key=lambda kv:(-kv[1][3],kv[1][2],kv[1][4])):
                if v[0]!=model or used+v[1]>max_tokens:continue
                out.append(k);used+=v[1];del self.items[k]
                if len(out)>=max_requests:break
            return out

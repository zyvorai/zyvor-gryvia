"""Bounded operation metrics with fixed label cardinality."""
import threading,math
class Metrics:
    OPS=("restore","dispatch","failover","eviction","placement")
    def __init__(self):
        self.lock=threading.Lock();self.rows={}
    def observe(self,operation,success,seconds):
        if operation not in self.OPS or type(success) is not bool or not math.isfinite(seconds) or seconds<0:raise ValueError("invalid metric")
        with self.lock:
            key=(operation,success);n,t=self.rows.get(key,(0,0.));self.rows[key]=(n+1,t+seconds)
    def render(self):
        with self.lock:
            lines=[]
            for (op,ok),(n,t) in sorted(self.rows.items()):
                labels='operation="%s",success="%s"'%(op,str(ok).lower())
                lines.extend(["gryvia_operations_total{"+labels+"} "+str(n),"gryvia_operation_seconds_sum{"+labels+"} "+str(t)])
            return "\n".join(lines)+"\n"

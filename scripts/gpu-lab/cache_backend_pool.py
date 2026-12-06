"""Model-aware backend selection with circuit breakers and no unsafe retries."""
from threading import Lock
from cache_circuit import Circuit
class Pool:
    def __init__(self,backends):
        self.rows={k:(frozenset(models),call,Circuit()) for k,(models,call) in backends.items()}
        self.active={k:0 for k in self.rows};self.lock=Lock()
    def __call__(self,tenant,body):
        with self.lock:
            choices=sorted(self.rows,key=lambda k:(self.active[k],k))
            for k in choices:
                models,call,circuit=self.rows[k]
                if body["model"] in models and circuit.allow():
                    self.active[k]+=1;break
            else:raise RuntimeError("no available backend")
        success=False
        try:
            result=call(tenant,body);success=True;return result
        finally:
            circuit.record(success)
            with self.lock:self.active[k]-=1

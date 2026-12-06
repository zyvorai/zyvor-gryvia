"""Static model-aware streaming backend routing without replay."""
from threading import Lock
from cache_circuit import Circuit
class Router:
    def __init__(self,backends):
        self.rows={k:(frozenset(models),call,Circuit()) for k,(models,call) in backends.items()}
        self.active=dict.fromkeys(self.rows,0);self.lock=Lock()
    def __call__(self,tenant,body):
        with self.lock:
            for k in sorted(self.rows,key=lambda k:(self.active[k],k)):
                models,call,circuit=self.rows[k]
                if body["model"] in models and circuit.allow():
                    self.active[k]+=1;break
            else:raise RuntimeError("no available streaming backend")
        success=False
        try:
            yield from call(tenant,body)
            success=True
        except GeneratorExit:
            success=True
            raise
        finally:
            circuit.record(success)
            with self.lock:self.active[k]-=1

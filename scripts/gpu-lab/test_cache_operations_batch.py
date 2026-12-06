import unittest
from cache_gpu_quota import Quotas
from cache_failover_execute import execute,Retryable
from cache_federation import rank
from cache_preemption import victims
from cache_lease_loop import LeaseLoop
class Tests(unittest.TestCase):
    def test_quota(self):
        q=Quotas({"a":(1,100)})
        with q.reserve("a",1,50):
            with self.assertRaises(RuntimeError):
                with q.reserve("a",1,1):pass
        self.assertEqual(q.used["a"],(0,0))
    def test_retry(self):
        calls=[]
        def op(w):
            calls.append(w)
            if len(calls)==1:raise Retryable()
            return w
        self.assertEqual(execute("r",["a","b"],op,sleep=lambda _:None),calls[-1])
        self.assertEqual(len(calls),2)
    def test_federation(self):
        c=dict(id="a",timestamp=10,cost=1,latency_ms=2,healthy=True,models=["m"],region="us",free_gpus=2,free_memory=100)
        self.assertEqual(rank([c],model="m",gpus=1,memory=50,now=11),["a"])
        self.assertEqual(rank([c],model="m",gpus=1,memory=50,now=100),[])
    def test_preemption(self):
        self.assertEqual(victims([dict(id="a",priority=1,gpus=2,preemptible=True)],2,3),["a"])
    def test_lease(self):
        with LeaseLoop(lambda:False,.01) as loop:
            self.assertTrue(loop.lost.wait(1))

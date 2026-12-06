import unittest
import tempfile
from pathlib import Path
from cache_queue import Queue
from cache_autoscale import recommend
from cache_persistent_queue import DurableQueue
class Tests(unittest.TestCase):
    def test_batch(self):
        q=Queue(clock=lambda:0)
        q.submit("a","m",4,1,10);q.submit("b","m",4,2,10)
        self.assertEqual(q.batch("m",4,2),["b"])
    def test_scale(self):
        self.assertEqual(recommend(queued=10,active=2,current=1,slots=4),4)
    def test_durable(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"q.db";now=[0]
            q=DurableQueue(p,lambda:now[0]);q.submit("t","a",b"x",100)
            _,_,lease=q.claim("t",1)
            now[0]=2
            q=DurableQueue(p,lambda:now[0]);_,_,new=q.claim("t")
            self.assertFalse(q.finish("t","a",lease,True))
            self.assertTrue(q.finish("t","a",new,True))

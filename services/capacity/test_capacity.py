import tempfile, unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from capacity import Capacity

class TestCapacity(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.c=Capacity(Path(self.tmp.name)/'db.sqlite')
        self.c.register_gpu('g1',80000,1000,100)
        self.c.register_tenant('a',80000,1000)
        self.c.register_tenant('b',80000,1000)
    def test_reserve(self):
        a=self.c.reserve('a1','a',40000,500,10,20)
        self.assertEqual(a,self.c.reserve('a1','a',40000,500,10,20))
        with self.assertRaises(ValueError): self.c.reserve('a1','a',1,1,10,20)
        self.c.reserve('b1','b',40000,500,10,20)
        with self.assertRaises(ValueError): self.c.reserve('b2','b',1,1,10,20)
        self.c.reserve('b3','b',80000,1000,20,30)
        self.assertEqual(self.c.statement('a',15,25)['total_nanocurrency'],250000)
    def test_quota(self):
        self.c.register_gpu('g2',80000)
        self.c.reserve('a1','a',80000,1000,0,10)
        with self.assertRaisesRegex(ValueError,'quota'): self.c.reserve('a2','a',1,1,0,10)
    def test_nonoverlapping(self):
        self.c.reserve('a1','a',40000,500,0,10)
        self.c.reserve('a2','a',40000,500,10,20)
        self.c.reserve('b1','b',40000,500,0,20)
    def test_concurrency(self):
        def run(t):
            try: self.c.reserve(t,t,80000,1000,0,10); return True
            except ValueError: return False
        with ThreadPoolExecutor(2) as pool: self.assertEqual(sum(pool.map(run,['a','b'])),1)
    def test_persistence(self):
        self.c.reserve('a1','a',40000,500,0,10)
        self.assertEqual(Capacity(self.c.path).statement('a',0,10)['total_nanocurrency'],500000)
    def test_invalid(self):
        for m in (-1,0,True,1.5):
            with self.assertRaises(ValueError): self.c.reserve('x','a',m,1,0,10)
        with self.assertRaises(ValueError): self.c.reserve('x','a',1,1,10,10)
if __name__=='__main__': unittest.main()

import unittest
from native_cuda import NativeEngine
from test_kernels import FakeCompute

class Driver(FakeCompute):
    def graph_create(self,calls): return calls
    def graph_launch(self,calls):
        for args in calls: self.add(*args)
    def graph_destroy(self,calls): pass

class GraphTest(unittest.TestCase):
    def setUp(self):
        self.e=NativeEngine(Driver(),128)
        self.a,self.b,self.c=[self.call("allocate",bytes=16)["handle"] for _ in range(3)]
    def call(self,op,**kw): return self.e.execute(dict(kw,op=op))
    def step(self,**kw):
        r=dict(op="vector_add",a=self.a,b=self.b,out=self.c,count=4)
        r.update(kw)
        return r
    def test_replay_and_retention(self):
        g=self.call("graph_create",steps=[self.step()])["handle"]
        for _ in range(2): self.assertTrue(self.call("graph_launch",handle=g)["completed"])
        with self.assertRaises(ValueError): self.call("free",handle=self.a)
        self.call("graph_destroy",handle=g)
        self.call("free",handle=self.a)
        with self.assertRaises(KeyError): self.call("graph_launch",handle=g)
    def test_validation(self):
        for steps in ([],[self.step(count=5)],[self.step(op="matmul")],[self.step()]*33):
            with self.assertRaises(ValueError): self.call("graph_create",steps=steps)
    def test_close(self):
        self.call("graph_create",steps=[self.step()])
        self.e.close()
        self.assertFalse(self.e.graphs.items)

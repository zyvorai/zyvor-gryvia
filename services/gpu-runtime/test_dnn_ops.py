import unittest
from native_cuda import NativeEngine
from native_dnn_plan import pooling_plan
from test_native_cuda import Fake

class Driver(Fake):
    def dnn_operation(self,op,args,stream):
        self.invocation=(op,args,stream)

class TestOps(unittest.TestCase):
    def setUp(self):
        self.e=NativeEngine(Driver(),256)
        self.a,self.b=[self.call("allocate",bytes=64)["handle"] for _ in range(2)]
    def call(self,op,**kw): return self.e.execute(dict(kw,op=op))
    def test_activation(self):
        for mode in ("relu","sigmoid","tanh"):
            self.assertEqual(self.call("activation",src=self.a,out=self.b,count=16,mode=mode),{"shape":[16],"dtype":"fp32"})
            self.assertEqual(self.e.driver.invocation[1][-1],mode)
    def test_activation_bounds(self):
        for count in (0,True,17):
            with self.assertRaises(ValueError): self.call("activation",src=self.a,out=self.b,count=count,mode="relu")
        with self.assertRaises(ValueError): self.call("activation",src=self.a,out=self.a,count=4,mode="relu")
    def test_pooling(self):
        for mode in ("max","average"):
            r=self.call("pooling",src=self.a,out=self.b,shape=[1,1,4,4],window=[2,2],stride=[2,2],mode=mode)
            self.assertEqual(r["shape"],[1,1,2,2])
    def test_pooling_bounds(self):
        for shape,window,stride in (([1,1,4,4],[5,2],[1,1]),([1,1,4,4],[2,2],[0,1]),([1,1,5,5],[2,2],[1,1])):
            with self.assertRaises(ValueError): pooling_plan(shape,window,stride,"max",64,64)
        with self.assertRaises(ValueError): pooling_plan([1,1,4,4],[2,2],[1,1],"max",64,4)

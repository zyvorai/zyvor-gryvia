import unittest
import struct
from native_cuda import NativeEngine
from test_native_cuda import Fake

class FakeCompute(Fake):
    def synchronize(self): pass
    def add(self,a,b,out,n):
        x=struct.unpack("<"+"f"*n,self.read(a,n*4))
        y=struct.unpack("<"+"f"*n,self.read(b,n*4))
        self.write(out,struct.pack("<"+"f"*n,*(i+j for i,j in zip(x,y))))

class KernelTest(unittest.TestCase):
    def setUp(self):
        self.driver=FakeCompute()
        self.engine=NativeEngine(self.driver,64)
    def call(self,op,**kw): return self.engine.execute(dict(kw,op=op))
    def test_vector(self):
        a,b,c=[self.call("allocate",bytes=8)["handle"] for _ in range(3)]
        self.driver.write(self.engine.buffers[a][0],struct.pack("<ff",1,2))
        self.driver.write(self.engine.buffers[b][0],struct.pack("<ff",3,4))
        self.call("vector_add",a=a,b=b,out=c,count=2)
        self.assertEqual(struct.unpack("<ff",self.driver.read(self.engine.buffers[c][0],8)),(4,6))
        self.assertTrue(self.call("synchronize")["synchronized"])
    def test_bounds(self):
        a=self.call("allocate",bytes=4)["handle"]
        for n in (0,2,True):
            with self.assertRaises(ValueError): self.call("vector_add",a=a,b=a,out=a,count=n)

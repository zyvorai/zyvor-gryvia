import ctypes as C
import unittest
from native_cuda import NativeEngine
from native_dnn import Dnn
from test_native_cuda import Fake

class FakeDnn(Fake):
    def softmax(self,*args): self.args=args

class DnnTest(unittest.TestCase):
    def setUp(self):
        self.e=NativeEngine(FakeDnn(),128)
        self.a,self.b=[self.e.execute({"op":"allocate","bytes":32})["handle"] for _ in range(2)]
    def request(self,**kw):
        r=dict(op="softmax",src=self.a,out=self.b,rows=2,cols=4)
        r.update(kw)
        return self.e.execute(r)
    def test_dispatch(self):
        self.assertEqual(self.request(),{"shape":[2,4],"dtype":"fp32"})
        self.assertEqual(self.e.driver.args[2:4],(2,4))
    def test_bounds(self):
        for kw in (dict(rows=0),dict(cols=True),dict(rows=3),dict(out=self.a)):
            with self.assertRaises(ValueError): self.request(**kw)
    def test_abi(self):
        d=Dnn.__new__(Dnn)
        d.handle=C.c_void_p(1)
        calls=[]
        d.call=lambda name,*args:calls.append((name,args))
        d.softmax(100,200,2,4)
        desc=next(args for name,args in calls if name=="cudnnSetTensor4dDescriptor")
        self.assertEqual(desc[1:],(0,0,2,4,1,1))
        args=next(args for name,args in calls if name=="cudnnSoftmaxForward")
        self.assertEqual(args[1:3],(1,1))
        self.assertEqual((args[5].value,args[8].value),(100,200))

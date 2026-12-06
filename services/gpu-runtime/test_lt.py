import ctypes as C
import unittest
from native_lt import Lt
from native_cuda import NativeEngine
from test_native_cuda import Fake

class Driver(Fake):
    def lt_matmul(self,*args): self.args=args

class LtTest(unittest.TestCase):
    def test_dispatch(self):
        e=NativeEngine(Driver(),256)
        a,b,c=[e.execute({"op":"allocate","bytes":64})["handle"] for _ in range(3)]
        req=dict(op="lt_matmul",a=a,b=b,out=c,m=2,n=4,k=3)
        for dtype in ("fp32","fp16","bf16"):
            self.assertEqual(e.execute(dict(req,dtype=dtype)),{"shape":[2,4],"dtype":"fp32"})
            self.assertEqual(e.driver.args[-2],dtype)
        for kw in (dict(dtype="fp8"),dict(m=True),dict(out=a),dict(k=100)):
            with self.assertRaises(ValueError): e.execute(dict(req,**kw))
    def test_layout_and_cleanup(self):
        lt=Lt.__new__(Lt)
        lt.handle=C.c_void_p(1)
        calls=[]
        def call(name,*args):
            calls.append((name,args))
            if name.endswith("Create"):
                C.cast(args[0],C.POINTER(C.c_void_p))[0]=len(calls)+1
        lt.call=call
        lt.matmul(100,200,300,2,4,3,"bf16")
        layouts=[args[1:] for name,args in calls if name=="cublasLtMatrixLayoutCreate"]
        self.assertEqual(layouts,[(14,4,3,4),(14,3,2,3),(0,4,2,4)])
        args=next(args for name,args in calls if name=="cublasLtMatmul")
        self.assertEqual(len(args),16)
        self.assertEqual((args[3].value,args[5].value,args[8].value,args[10].value),(200,100,300,300))
        self.assertEqual(args[-4:],(None,None,0,None))
        self.assertEqual(sum(name.endswith("Destroy") for name,_ in calls),4)
    def test_cleanup_on_failure(self):
        lt=Lt.__new__(Lt)
        lt.handle=C.c_void_p(1)
        calls=[]
        def call(name,*args):
            calls.append(name)
            if name=="cublasLtMatmul": raise RuntimeError("unsupported")
        lt.call=call
        with self.assertRaises(RuntimeError): lt.matmul(1,2,3,2,2,2,"fp32")
        self.assertEqual(sum(name.endswith("Destroy") for name in calls),4)

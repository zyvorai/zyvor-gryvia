import ctypes as C
import unittest
from native_lt import Lt
from native_cuda import NativeEngine
from test_lt import Driver

class EpilogueTest(unittest.TestCase):
    def test_dispatch(self):
        e=NativeEngine(Driver(),320)
        a,b,c,bias=[e.execute({"op":"allocate","bytes":64})["handle"] for _ in range(4)]
        req=dict(op="lt_matmul",a=a,b=b,out=c,m=2,n=4,k=3)
        for mode in ("bias","relu_bias","gelu_bias"):
            self.assertEqual(e.execute(dict(req,epilogue=mode,bias=bias)),{"shape":[2,4],"dtype":"fp32"})
            self.assertEqual(e.driver.args[-2:],(mode,e.buffers[bias][0]))
        for mode in ("relu","gelu"):
            e.execute(dict(req,epilogue=mode))
            self.assertEqual(e.driver.args[-2:],(mode,None))
        for changes in (dict(epilogue="bad"),dict(epilogue="bias"),dict(bias=bias),dict(epilogue="relu_bias",bias=c)):
            with self.assertRaises(ValueError): e.execute(dict(req,**changes))
        small=e.execute({"op":"allocate","bytes":4})["handle"]
        with self.assertRaises(ValueError): e.execute(dict(req,epilogue="bias",bias=small))
    def test_attributes(self):
        lt=Lt.__new__(Lt)
        lt.handle=C.c_void_p(1)
        attributes=[]
        def call(name,*args):
            if name=="cublasLtMatmulDescSetAttribute":
                _,attr,ptr,size=args
                kind=C.c_uint32 if attr==7 else C.c_void_p
                self.assertEqual(size,C.sizeof(kind))
                attributes.append((attr,C.cast(ptr,C.POINTER(kind)).contents.value))
        lt.call=call
        lt.matmul(100,200,300,2,4,3,"fp32",None,"gelu_bias",400)
        self.assertEqual(attributes,[(7,36),(8,400)])
    def test_invalid_native(self):
        lt=Lt.__new__(Lt)
        lt.handle=C.c_void_p(1)
        lt.call=lambda *args:None
        for mode,bias in (("bias",None),("default",100),("invalid",None)):
            with self.assertRaises(ValueError): lt.matmul(1,2,3,2,2,2,"fp32",None,mode,bias)

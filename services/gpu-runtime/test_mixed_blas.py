import ctypes as C
import unittest
from native_blas import Blas
from native_cuda import NativeEngine
from test_native_cuda import Fake

class Driver(Fake):
    def gemm_batched(self,*args): self.args=args

class MixedTest(unittest.TestCase):
    def setUp(self):
        self.e=NativeEngine(Driver(),256)
        self.a,self.b,self.c=[self.e.execute({"op":"allocate","bytes":64})["handle"] for _ in range(3)]
    def run_gemm(self,**kw):
        r=dict(op="gemm_batched",a=self.a,b=self.b,out=self.c,m=2,n=2,k=3,batch=2,dtype="fp16")
        r.update(kw)
        return self.e.execute(r)
    def test_types(self):
        for dtype in ("fp16","bf16","fp32"):
            self.assertEqual(self.run_gemm(dtype=dtype),{"shape":[2,2,2],"dtype":"fp32"})
            self.assertEqual(self.e.driver.args[-2],dtype)
    def test_bounds(self):
        for kw in (dict(dtype="fp8"),dict(batch=True),dict(batch=129),dict(out=self.a),dict(m=4096,n=4096,k=4096),dict(batch=5)):
            with self.assertRaises(ValueError): self.run_gemm(**kw)
    def test_int8(self):
        self.assertEqual(self.run_gemm(dtype="int8",m=2,n=4,k=4,batch=1),{"shape":[1,2,4],"dtype":"int32"})
        with self.assertRaises(ValueError): self.run_gemm(dtype="int8")
    def test_int8_abi(self):
        b=Blas.__new__(Blas)
        b.handle=C.c_void_p(1)
        b.bind=lambda *args:None
        calls=[]
        b.call=lambda name,*args:calls.append((name,args))
        b.gemm_batched(100,200,300,2,4,4,1,"int8")
        _,args=calls[-1]
        self.assertEqual((args[8],args[12],args[17],args[21]),(3,3,10,72))
        self.assertEqual(C.cast(args[6],C.POINTER(C.c_int32)).contents.value,1)
    def test_abi(self):
        b=Blas.__new__(Blas)
        b.handle=C.c_void_p(1)
        b.bind=lambda *args:None
        calls=[]
        b.call=lambda name,*args:calls.append((name,args))
        b.gemm_batched(100,200,300,2,4,3,5,"bf16")
        name,args=calls[-1]
        self.assertEqual(name,"cublasGemmStridedBatchedEx")
        self.assertEqual(len(args),23)
        self.assertEqual(args[1:6],(0,0,4,2,3))
        self.assertEqual((args[7].value,args[8],args[9],args[10]),(200,14,4,12))
        self.assertEqual((args[11].value,args[12],args[13],args[14]),(100,14,3,6))
        self.assertEqual((args[16].value,args[17:]),(300,(0,4,8,5,68,-1)))

import ctypes as C
import struct
import unittest
from native_cuda import NativeEngine
from native_blas import Blas
from test_native_cuda import Fake

class Compute(Fake):
    def matmul(self,a,b,out,m,n,k,stream):
        x=struct.unpack("<"+"f"*(m*k),self.read(a,m*k*4))
        y=struct.unpack("<"+"f"*(k*n),self.read(b,k*n*4))
        z=[sum(x[i*k+t]*y[t*n+j] for t in range(k)) for i in range(m) for j in range(n)]
        self.write(out,struct.pack("<"+"f"*(m*n),*z))

class MatmulTest(unittest.TestCase):
    def setUp(self):
        self.e=NativeEngine(Compute(),128)
        self.a,self.b,self.c=[self.e.execute({"op":"allocate","bytes":24})["handle"] for _ in range(3)]
    def request(self,**kw):
        r=dict(op="matmul",a=self.a,b=self.b,out=self.c,m=2,n=2,k=3)
        r.update(kw)
        return self.e.execute(r)
    def test_rectangular(self):
        self.e.driver.write(self.e.buffers[self.a][0],struct.pack("<6f",1,2,3,4,5,6))
        self.e.driver.write(self.e.buffers[self.b][0],struct.pack("<6f",7,8,9,10,11,12))
        self.assertEqual(self.request()["shape"],[2,2])
        self.assertEqual(struct.unpack("<4f",self.e.driver.read(self.e.buffers[self.c][0],16)),(58,64,139,154))
    def test_invalid(self):
        for args in (dict(out=self.a),dict(m=0),dict(k=True),dict(m=3),dict(m=4096,n=4096,k=4096)):
            with self.assertRaises(ValueError): self.request(**args)
    def test_column_major_mapping(self):
        b=Blas.__new__(Blas)
        b.handle=C.c_void_p(1)
        calls=[]
        b.call=lambda name,*args:calls.append((name,args))
        b.matmul(100,200,300,2,4,3)
        name,args=calls[-1]
        self.assertEqual(name,"cublasSgemm_v2")
        self.assertEqual(args[1:6],(0,0,4,2,3))
        self.assertEqual((args[7].value,args[8],args[9].value,args[10],args[12].value,args[13]),(200,4,100,3,300,4))

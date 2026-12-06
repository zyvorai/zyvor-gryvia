import base64
import unittest
from native_cuda import NativeEngine

class Fake:
    def __init__(self): self.mem={}; self.next=100
    def alloc(self,n):
        p=self.next; self.next+=n+1; self.mem[p]=bytearray(n); return p
    def free(self,p): del self.mem[p]
    def locate(self,p,n):
        for start,b in self.mem.items():
            if start<=p and p+n<=start+len(b): return b,p-start
        raise RuntimeError("invalid pointer")
    def write(self,p,d):
        b,o=self.locate(p,len(d)); b[o:o+len(d)]=d
    def read(self,p,n):
        b,o=self.locate(p,n); return bytes(b[o:o+n])
    def close(self): self.mem.clear()

class NativeTest(unittest.TestCase):
    def setUp(self): self.e=NativeEngine(Fake(),16)
    def call(self,op,**kw): return self.e.execute(dict(kw,op=op))
    def test_roundtrip(self):
        h=self.call("allocate",bytes=8)["handle"]
        self.call("write",handle=h,offset=2,data="YWJj")
        self.assertEqual(base64.b64decode(self.call("read",handle=h,bytes=8)["data"]),b"\x00\x00abc\x00\x00\x00")
        self.call("free",handle=h)
        self.assertEqual(self.call("status")["used_bytes"],0)
    def test_bounds(self):
        h=self.call("allocate",bytes=16)["handle"]
        with self.assertRaises(ValueError): self.call("allocate",bytes=1)
        with self.assertRaises(ValueError): self.call("read",handle=h,offset=15,bytes=2)
        with self.assertRaises(ValueError): self.call("write",handle=h,offset=15,data="YWJj")
    def test_close(self):
        self.call("allocate",bytes=8)
        self.e.close()
        with self.assertRaises(RuntimeError): self.call("status")

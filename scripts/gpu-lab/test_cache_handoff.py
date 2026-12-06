import hashlib
import unittest
from cache_handoff import manifest,restore
from cache_transport import select
class Tests(unittest.TestCase):
    def test_handoff(self):
        data=b"kv"
        d=hashlib.sha256(data).hexdigest()
        class T:
            def get(self,digest):return data
        m=manifest("m","layout",[d])
        self.assertEqual(restore(m,T(),model="m",layout="layout"),[data])
        with self.assertRaises(ValueError):restore(m,T(),model="other",layout="layout")
        with self.assertRaises(MemoryError):restore(m,T(),model="m",layout="layout",max_bytes=1)
    def test_fallback(self):
        self.assertEqual(select({"rdma":(False,"r"),"https":(True,"h")}),"h")

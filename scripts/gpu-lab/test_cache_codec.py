import unittest
import hashlib
from cache_codec import encode,decode
from cache_gpu_placement import rank

class CodecTests(unittest.TestCase):
    def test_roundtrip(self):
        data=b"x"*4096
        digest=hashlib.sha256(data).hexdigest()
        self.assertEqual(decode(encode(data),digest),data)
        with self.assertRaises(ValueError):decode(encode(data),digest,100)
    def test_locality(self):
        peers=[dict(origin="a",node="remote",healthy=True),dict(origin="b",node="local",numa=0,healthy=True),dict(origin="c",node="local",healthy=False)]
        self.assertEqual([p["origin"] for p in rank(peers,node="local",numa=0,fabric=None)],["b","a"])

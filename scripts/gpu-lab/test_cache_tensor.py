import unittest
from cache_tensor import pack,unpack
class TensorTests(unittest.TestCase):
    def test_roundtrip(self):
        p=pack("float16",[2,2],bytes(8))
        self.assertEqual(unpack(p)[1],bytes(8))
        with self.assertRaises(ValueError):unpack(p[:-1])
    def test_limits(self):
        with self.assertRaises(ValueError):pack("float32",[1000000,1000000],b"")
        with self.assertRaises(ValueError):pack("float16",[True],b"xx")

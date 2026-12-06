import unittest
from cache_tensor import pack,unpack
from cache_memory_stats import advise
class Tests(unittest.TestCase):
    def test_fp8(self):
        for dtype in ("float8_e4m3fn","float8_e5m2","float8_e4m3fnuz","float8_e5m2fnuz"):
            self.assertEqual(unpack(pack(dtype,[4],b"abcd"))[1],b"abcd")
    def test_advice(self):
        self.assertTrue(advise(dict(inactive_split_ratio=.4,reserved_bytes=100,allocated_bytes=50))["review_allocator"])

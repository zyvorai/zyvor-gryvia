import unittest
from cache_store import CacheStore

class CacheTests(unittest.TestCase):
    def test_isolation(self):
        s=CacheStore(8,4)
        d=s.put("a",b"abcd")
        self.assertIsNone(s.get("b",d))
        self.assertEqual(s.get("a",d),b"abcd")
        s.put("a",b"efgh")
        self.assertIsNone(s.get("a",d))
        self.assertEqual(s.total,4)
    def test_global(self):
        s=CacheStore(8,4)
        d=s.put("a",b"aaaa")
        s.put("b",b"bbbb")
        s.put("c",b"cccc")
        self.assertIsNone(s.get("a",d))
        self.assertEqual(s.total,8)
        with self.assertRaises(ValueError):s.put("a",b"12345")
if __name__=="__main__":
    unittest.main()

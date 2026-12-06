import unittest
from cache_sqlite import SQLiteCache

class TTLTests(unittest.TestCase):
    def test_expiration(self):
        now=[100]
        s=SQLiteCache(":memory:",100,50,ttl_seconds=5,clock=lambda:now[0])
        try:
            d=s.put("tenant",b"hello")
            self.assertEqual(s.get("tenant",d),b"hello")
            now[0]=105
            self.assertIsNone(s.get("tenant",d))
        finally:s.close()

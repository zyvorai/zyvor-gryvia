import unittest
from cache_etcd_claim import Claims
class Tests(unittest.TestCase):
    def test_keys(self):
        c=Claims(None)
        self.assertEqual(c.key("tenant","job"),"/gryvia/claims/tenant/job")
        with self.assertRaises(ValueError):c.key("a/b","job")
        with self.assertRaises(ValueError):c.acquire("a","b",0)
    def test_prefix(self):
        with self.assertRaises(ValueError):Claims(None,"relative")

import unittest
from types import SimpleNamespace
from cache_etcd_fence import FencedClaims
class Tests(unittest.TestCase):
    def test_acquire(self):
        lease=object()
        c=SimpleNamespace(acquire=lambda *a:("abc",lease),key=lambda *a:"key",client=SimpleNamespace(get=lambda k:(b"abc",SimpleNamespace(create_revision=42))))
        self.assertEqual(FencedClaims(c).acquire("t","r"),("abc",lease,42))
        c.client.get=lambda k:(b"other",None)
        self.assertIsNone(FencedClaims(c).acquire("t","r"))
    def test_result_limit(self):
        with self.assertRaises(ValueError):FencedClaims(None).commit("t","r","x",1,b"x"*65537)

import unittest
from cache_backend_readiness import Readiness
class Tests(unittest.TestCase):
    def test_expiry(self):
        now=[0];r=Readiness(["a","b"],5,lambda:now[0])
        self.assertFalse(r.ready());r.record("a",True);self.assertTrue(r.ready())
        now[0]=6;self.assertFalse(r.ready())

import unittest
from cache_deadline import rank
from cache_dependencies import ready
from cache_oversubscription import admit
from cache_marketplace import offers
class Tests(unittest.TestCase):
    def test_deadline(self):
        self.assertEqual(rank([dict(id="a",deadline=10,duration=5,priority=1)],6),[])
    def test_dependencies(self):
        self.assertEqual(ready({"a":[],"b":["a"]},[]),["a"])
        with self.assertRaises(ValueError):ready({"a":["b"],"b":["a"]},[])
    def test_pressure(self):
        self.assertTrue(admit(100,80,40,ratio=1.5))
        self.assertFalse(admit(100,80,40,ratio=1.5,pressure=True))
    def test_offers(self):
        self.assertEqual(offers([dict(id="a",vendor="amd",available=2,rate="1.5",expires_at=10)],vendor="amd",count=2,now=1,max_rate=2),["a"])

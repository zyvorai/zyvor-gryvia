import unittest
from cache_request import Coordinator
from cache_handoff import manifest
class CoordinatorTests(unittest.TestCase):
    def test_lifecycle(self):
        c=Coordinator()
        k=c.create("a","m")
        with self.assertRaises(KeyError):c.claim("b",k)
        c.publish("a",k,manifest("m","layout",["a"*64]))
        lease,spec=c.claim("a",k)
        with self.assertRaises(ValueError):c.claim("a",k)
        c.finish("a",k,lease,False)
        lease2,_=c.claim("a",k)
        with self.assertRaises(ValueError):c.finish("a",k,lease,True)
        c.finish("a",k,lease2,True)
    def test_expiration(self):
        now=[0]
        c=Coordinator(1,1,lambda:now[0])
        k=c.create("a","m")
        now[0]=2
        with self.assertRaises(KeyError):c.claim("a",k)
        c.create("a","m")

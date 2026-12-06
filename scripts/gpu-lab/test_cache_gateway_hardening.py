import unittest
from cache_gateway_keys import Keys
from cache_gateway_concurrency import Capacity
from cache_gateway_metrics import Metrics
from cache_gateway_guard import wrap,Rejected
class Tests(unittest.TestCase):
    def test_keys(self):
        k=Keys(lambda:1);k.add("a","x"*32,"t",["m"],5);self.assertEqual(k.authorize("x"*32,"m"),"t");self.assertIsNone(k.authorize("x"*32,"n"));k.revoke("a");self.assertIsNone(k.authorize("x"*32,"m"))
    def test_capacity(self):
        c=Capacity(2,1)
        with c.acquire("t") as ok:
            self.assertTrue(ok)
            with c.acquire("t") as other:self.assertFalse(other)
        self.assertEqual(c.active,0)
    def test_guard(self):
        m=Metrics();f=wrap(lambda t,b:{"ok":True},Capacity(1,1),m,lambda t,model:model=="m")
        self.assertEqual(f("t",{"model":"m"}),{"ok":True})
        with self.assertRaises(Rejected):f("t",{"model":"n"})
        self.assertIn('status="4xx"} 1',m.render())

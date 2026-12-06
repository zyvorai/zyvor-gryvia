import unittest
from cache_gang import Gang
from cache_elastic import resize
from cache_spot_recovery import action
from cache_lora_placement import rank,evict
from cache_chargeback import charge
from cache_vendor_policy import select
from cache_sla_window import Window
class Tests(unittest.TestCase):
    def test_gang(self):
        g=Gang(["a","b"]);self.assertEqual(g.reserve("x",3),[])
        self.assertEqual(g.reserve("x",2),["a","b"]);g.release("x")
        self.assertEqual(g.reserve("y",1),["a"])
    def test_elastic(self):
        self.assertTrue(resize(2,4,1,8,False)["blocked"])
    def test_spot(self):
        self.assertEqual(action(1,2,True,True),"restore_then_requeue")
    def test_lora(self):
        self.assertEqual(rank([dict(id="a",healthy=True,adapters=["m"],queue=1)],"m",10),["a"])
        self.assertEqual(evict([],1),[])
    def test_charge(self):
        self.assertEqual(charge(2,3600,3)["cost"],"6")
    def test_vendor(self):
        self.assertEqual(select([dict(id="a",healthy=True,vendor="amd",free_memory=10)],["amd"],5),["a"])
    def test_sla(self):
        w=Window();w.observe(False,2);self.assertTrue(w.report(1,.99)["violation"])

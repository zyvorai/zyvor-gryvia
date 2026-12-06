import unittest,tempfile
from pathlib import Path
from cache_inference_route import rank
from cache_token_billing import bill
from cache_dynamic_batch import batch
from cache_market_ledger import Ledger
from cache_util_forecast import forecast
from cache_sla_action import action
class Tests(unittest.TestCase):
    def test_route(self):
        self.assertEqual(rank([dict(id="a",healthy=True,timestamp=1,models=["m"],free_tokens=10,queue=0,latency_ms=1)],"m",5,2),["a"])
    def test_bill(self):
        self.assertEqual(bill(1000000,1000000,2,3),"5")
    def test_batch(self):
        r=dict(id="a",deadline=10,tokens=4,priority=1,model="m",tenant="t")
        self.assertEqual(batch([r,dict(r,id="b",tenant="u")],10,2,0),["a"])
    def test_reserve(self):
        with tempfile.TemporaryDirectory() as d:
            l=Ledger(str(Path(d)/"db"));self.assertTrue(l.reserve("a","gpu","t",1,5))
            self.assertFalse(l.reserve("b","gpu","u",4,6));self.assertTrue(l.reserve("b","gpu","u",5,6))
            self.assertFalse(l.cancel("a","u"));self.assertTrue(l.cancel("a","t"))
    def test_forecast(self):
        self.assertEqual(forecast([10,20],.5),15)
    def test_sla(self):
        self.assertEqual(action({"violation":True},10,9,5,True),"cooldown")

import unittest
from cache_budget import Budget
from cache_dynamic_price import quote
from cache_auction import winner
from cache_util_anomaly import detect
from cache_training_topology import select
from cache_profile import summarize
class Tests(unittest.TestCase):
    def test_budget(self):
        b=Budget(100);self.assertTrue(b.reserve("a",80));self.assertFalse(b.reserve("b",30));b.settle("a",50);self.assertTrue(b.reserve("b",50))
    def test_quote(self):
        self.assertEqual(quote(100,10,10,150),150)
    def test_auction(self):
        self.assertEqual(winner([dict(id="a",amount=10,expires=5,created=1)],5,2),"a")
    def test_anomaly(self):
        self.assertTrue(detect([50]*5,90)["anomaly"])
    def test_topology(self):
        self.assertEqual(select(["a","b","c"],{("a","b"):10,("a","c"):20},2),["a","c"])
    def test_profile(self):
        self.assertEqual(summarize([(10,2),(20,3)])["tokens_per_second"],6)

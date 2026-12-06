import unittest
from cache_capacity_policy import fit,forecast
from cache_mig_plan import select,reconfigure_allowed
from cache_energy_budget import estimate
from cache_failure_trend import assess
from cache_recovery_plan import decide
from cache_fragmentation_plan import assess as fragmentation
from cache_topology_policy import select as topology
from cache_slo_policy import recommend
from cache_maintenance import allowed
from cache_audit_event import event
class Tests(unittest.TestCase):
    def test_capacity(self):
        self.assertEqual(fit([dict(id="a",healthy=True,free_memory=20)],dict(memory=10,count=1)),["a"])
        self.assertEqual(forecast([(0,10),(10,20)],10),30)
    def test_mig(self):
        self.assertEqual(select([dict(id="a",profile="1g",available=True,healthy=True)],"1g",1),["a"])
        self.assertFalse(reconfigure_allowed({}))
    def test_energy(self):
        self.assertEqual(estimate(1000,3600,400,.1)["kwh"],1)
    def test_trend(self):
        self.assertTrue(assess([(0,60),(10,65),(20,70)])["warning"])
    def test_recovery(self):
        self.assertEqual(decide({},{}),"operator_review")
    def test_fragmentation(self):
        self.assertTrue(fragmentation([4,4],6)["fragmented"])
    def test_topology(self):
        self.assertEqual(topology([dict(id="a",healthy=True,free_memory=10,fabric="f")],1,5),["a"])
    def test_slo(self):
        self.assertEqual(recommend(2,10,200,100,1,4),3)
    def test_maintenance(self):
        self.assertFalse(allowed({})["allowed"])
    def test_audit(self):
        self.assertIn("completed",event("a","t","restore","r","completed"))

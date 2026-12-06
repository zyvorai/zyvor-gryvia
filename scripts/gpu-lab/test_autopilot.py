import unittest
from autopilot import decide

class AutopilotTests(unittest.TestCase):
    def setUp(self):
        self.samples=[dict(timestamp=t,temperature_c=90,uncorrected_ecc=0) for t in (10,20,30)]
    def test_guards(self):
        self.assertEqual(decide(self.samples,40)["action"],"recommend_cordon")
        self.assertEqual(decide(self.samples,40,active_jobs=1,disruption_allowed=True)["action"],"recommend_checkpoint")
        result=decide(self.samples,40,active_jobs=1,checkpoint_ready=True,disruption_allowed=True)
        self.assertEqual(result["action"],"recommend_drain")
        self.assertFalse(result["executed"])
    def test_stale(self):
        self.assertEqual(decide(self.samples,200)["action"],"observe")
        self.assertEqual(decide(self.samples,20)["action"],"observe")
    def test_transient(self):
        self.samples[0]["temperature_c"]=50
        self.assertEqual(decide(self.samples,40)["action"],"observe")
    def test_missing(self):
        self.samples[0]["uncorrected_ecc"]=None
        self.assertEqual(decide(self.samples,40)["action"],"observe")
if __name__=="__main__":
    unittest.main()

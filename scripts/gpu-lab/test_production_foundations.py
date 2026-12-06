import unittest
from recovery_plan import plan
from cache_transfer import fetch

class FoundationsTests(unittest.TestCase):
    def test_recovery(self):
        j=dict(uid="a",failed=True,owner_confirmed=True,attempts=0,max_attempts=2,previous_instance_fenced=True,checkpoint=dict(verified=True,job_uid="a",timestamp=100))
        self.assertEqual(plan(j,110),"restore_review")
        self.assertEqual(plan(j,4000),"hold")
        j["previous_instance_fenced"]=False
        self.assertEqual(plan(j,110),"hold")
    def test_origin(self):
        with self.assertRaises(ValueError):
            fetch("https://other.example/cache",trusted_origin="https://cache.example",token="x",digest="a"*64)
if __name__=="__main__":
    unittest.main()

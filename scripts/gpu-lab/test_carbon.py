import unittest
from carbon import rank

class CarbonTests(unittest.TestCase):
    def test_rank(self):
        site=dict(id="a",region="eu",forecast_at=100,valid_until=10000,start_at=100,grams_per_kwh=200,pue=1.2,available_gpus=4)
        clean=dict(site,id="b",grams_per_kwh=50)
        forbidden=dict(clean,id="c",region="us")
        stale=dict(clean,id="d",forecast_at=0)
        late=dict(clean,id="e",start_at=5000)
        result=rank([site,clean,forbidden,stale,late],now=100,deadline=4000,duration_hours=1,gpu_count=2,gpu_watts=500,allowed_regions={"eu"},max_age=50)
        self.assertEqual([r["site"] for r in result],["b","a"])
        self.assertAlmostEqual(result[0]["estimated_co2e_grams"],60)
        self.assertFalse(result[0]["reserved"])
    def test_invalid(self):
        with self.assertRaises(ValueError):
            rank([],now=100,deadline=99,duration_hours=1,gpu_count=1,gpu_watts=500,allowed_regions={"eu"})
if __name__=="__main__":
    unittest.main()

import unittest
from early_warning import assess

def samples():
    return [dict(timestamp=i*60,temperature_c=60+i*3,corrected_ecc=0,uncorrected_ecc=0) for i in range(5)]

class WarningTests(unittest.TestCase):
    def test_projection(self):
        report=assess(samples(),240)
        self.assertIn("thermal_projection",report["signals"])
        self.assertEqual(report["thermal_c_per_minute"],3)
        self.assertIsNone(report["failure_probability"])
    def test_stale(self):
        self.assertEqual(assess(samples(),1000)["state"],"unknown")
    def test_reset(self):
        rows=samples()
        for r in rows:r["temperature_c"]=50
        rows[0]["corrected_ecc"]=10
        self.assertEqual(assess(rows,240)["state"],"unknown")
        rows[-1]["uncorrected_ecc"]=1
        self.assertIn("uncorrected_ecc_increasing",assess(rows,240)["signals"])
if __name__=="__main__":
    unittest.main()

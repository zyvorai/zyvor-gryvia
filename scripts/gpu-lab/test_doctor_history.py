import sqlite3
import unittest
from doctor import diagnose, affinity_candidates
from history import ingest, trends

def sample(day=1, temp=90, ecc=1):
    return {"schema":"gryvia.gpu-passport/v1", "observed_at":f"2026-12-{day:02d}T00:00:00+00:00",
            "devices":[{"uuid":"GPU-a","temperature.gpu":temp,"ecc.errors.uncorrected.volatile.total":ecc}]}

class EvidenceTests(unittest.TestCase):
    def test_doctor(self):
        self.assertEqual(len(diagnose(sample())["findings"]), 2)
        self.assertEqual(diagnose(sample(temp=None,ecc=0))["findings"][0]["state"], "unknown")
        self.assertFalse(diagnose(sample())["certified"])

    def test_affinity(self):
        self.assertEqual(affinity_candidates("00000000:01:00.0", ["0000:01:01.0","0000:02:00.0"]), ["0000:01:01.0"])

    def test_history(self):
        with sqlite3.connect(":memory:") as db:
            ingest(db, sample())
            ingest(db, sample())
            ingest(db, sample(2,95,2))
            report = trends(db,"GPU-a")
            self.assertEqual(report["samples"],2)
            self.assertEqual(report["temperature_delta"],5)
            self.assertTrue(report["ecc_counter_increased"])
            with self.assertRaises(ValueError):
                ingest(db,sample(2,96,2))
            self.assertEqual(trends(db,"GPU-a")["peak_temperature"],95)

if __name__ == "__main__":
    unittest.main()

import unittest
from passport import parse

class PassportTest(unittest.TestCase):
    def test_inventory(self):
        result = parse("GPU-b, H100, 0000:01:00.0, 550, 81920, 45, 100, 0\nGPU-a, A100, 0000:02:00.0, 550, 40960, 50, 120, 2")
        self.assertEqual([d["uuid"] for d in result], ["GPU-a", "GPU-b"])
        self.assertEqual(result[0]["memory_health"], "review")
        self.assertEqual(result[1]["memory_health"], "no_uncorrected_errors_reported")

    def test_unknown(self):
        result = parse("GPU-a, GPU, bus, driver, N/A, NaN, -1, [Not Supported]")[0]
        self.assertIsNone(result["memory.total"])
        self.assertIsNone(result["temperature.gpu"])
        self.assertIsNone(result["power.draw"])
        self.assertEqual(result["memory_health"], "unknown")

    def test_bad_input(self):
        for raw in ("", "GPU-a, GPU", "MIG-a, GPU, bus, driver, 1, 2, 3, 0"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse(raw)

    def test_duplicate(self):
        row = "GPU-a, GPU, bus, driver, 1, 2, 3, 0"
        with self.assertRaises(ValueError):
            parse(row + "\n" + row)

if __name__ == "__main__":
    unittest.main()

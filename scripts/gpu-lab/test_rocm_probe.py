import unittest
from rocm_probe import parse

class ROCmTests(unittest.TestCase):
    def test_agents(self):
        report=parse("""Agent 1
  Name: CPU
  Device Type: CPU
Agent 2
  Name: gfx942
  Uuid: GPU-abcd
  Marketing Name: AMD Instinct MI300X
  Device Type: GPU
Agent 3
  Name: gfx1100
  Uuid: GPU-XX
  Device Type: GPU
""")
        self.assertEqual(len(report["gpu_agents"]),2)
        self.assertEqual(report["gpu_agents"][0]["architecture"],"gfx942")
        self.assertIsNone(report["gpu_agents"][1]["uuid"])
        self.assertFalse(report["compute_certified"])
    def test_empty(self):
        self.assertEqual(parse("unrecognized output")["gpu_agents"],[])
if __name__=="__main__":
    unittest.main()

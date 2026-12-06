import unittest
from dra_audit import audit

def slice_(count=1):
    return {"metadata":{"name":"s"},"spec":{"driver":"gpu.example","pool":{"name":"p","generation":1,"resourceSliceCount":count},"devices":[{"name":"gpu0"}]}}
def claim(name,device):
    return {"metadata":{"namespace":"ns","name":name},"status":{"allocation":{"devices":{"results":[{"driver":"gpu.example","pool":"p","device":device}]}}}}
class AuditTests(unittest.TestCase):
    def test_missing(self):
        self.assertEqual(audit([claim("a","gpu1")],[slice_()])["findings"][0]["state"],"device_missing")
    def test_incomplete(self):
        self.assertEqual(audit([claim("a","gpu1")],[slice_(2)])["findings"][0]["state"],"inventory_unknown")
    def test_shared(self):
        report=audit([claim("a","gpu0"),claim("b","gpu0")],[slice_()])
        self.assertEqual(report["findings"],[])
        self.assertEqual(report["shared_devices"][0]["claims"],["ns/a","ns/b"])
        self.assertFalse(report["certified"])
if __name__=="__main__":
    unittest.main()

import unittest
from baremetal_readiness import assess

class ReadinessTests(unittest.TestCase):
    def test_gates(self):
        req=dict(gpu_count=2,memory_mib=100,disk_free_mib=200,architectures=["x86_64"])
        host=dict(maintenance_approved=True,active_workloads=0,inventory_verified=True,management_reachable=True,secure_boot=True,iommu=True,gpu_count=4,memory_mib=100,disk_free_mib=200,architecture="x86_64")
        self.assertTrue(assess(host,req)["ready_for_review"])
        for key in host:
            missing=dict(host)
            del missing[key]
            self.assertFalse(assess(missing,req)["ready_for_review"],key)
        host["active_workloads"]=1
        self.assertFalse(assess(host,req)["ready_for_review"])
        self.assertFalse(assess(host,req)["provisioned"])
if __name__=="__main__":
    unittest.main()

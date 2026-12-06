import unittest
import gpu_operations_planner as p

class PlannerTests(unittest.TestCase):
    def test_inventory(self):
        self.assertEqual(p.inventory([{"metadata":{"name":"a"},"status":{"allocatable":{"amd.com/gpu":"2"}}}])[0]["vendor"],"amd")
    def test_doctor(self):
        self.assertEqual(p.doctor({})["state"],"unknown")
        self.assertEqual(p.doctor(dict(temperature_c=60,ecc_uncorrected=0,xid=79,driver_ok=True))["state"],"critical")
    def test_placement_and_simulation(self):
        d=dict(id="a",healthy=True,vendor="nvidia",free_mib=100,free_milli=1000,isolation_verified=True)
        j=dict(id="1",memory_mib=60,milli_gpu=500)
        self.assertEqual(p.simulate([d],[j,dict(j,id="2")]),[{"job":"1","device":"a"},{"job":"2","device":None}])
        self.assertIsNone(p.placement([dict(d,isolation_verified=False)],60,500))
    def test_route(self):
        w=dict(id="a",healthy=True,tenant="t",role="decode",queued_tokens=1,prefixes=["x"])
        self.assertEqual(p.route([w],"x","t"),"a")
        self.assertIsNone(p.route([w],"x","other"))
    def test_energy(self):
        self.assertEqual(p.energy([(0,100),(10,200)])["joules"],1500)
        with self.assertRaises(ValueError): p.energy([(0,100),(100,200)])
    def test_quote(self):
        self.assertEqual(p.quote(1800,2,"0.40"),"0.400000")
    def test_recovery(self):
        self.assertIsNone(p.recovery([dict(id="a",step=3,digest="x",verified=False)],"x"))
    def test_attestation(self):
        self.assertFalse(p.attestation({"nonce":"x","signature_verified":True},"x"))
    def test_fabric(self):
        self.assertFalse(p.fabric([dict(id="a",expected_gbps=100,observed_gbps=90,fresh=False,errors=0)])[0]["qualified"])

if __name__ == "__main__":
    unittest.main()

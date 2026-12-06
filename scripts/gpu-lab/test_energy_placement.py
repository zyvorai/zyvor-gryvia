import unittest
from energy_placement import plan, energy_kwh

def gpu(uuid,node,power=200,temp=50,available=True):
    return dict(uuid=uuid,node=node,power_limit_w=power,temperature_c=temp,available=available,free_memory_mib=40000)

class EnergyTests(unittest.TestCase):
    def test_selection(self):
        devices=[gpu("a","n1",300),gpu("b","n1",300),gpu("c","n2",150),gpu("d","n2",150)]
        result=plan(devices,2,20000,600)
        self.assertEqual(result["devices"],["c","d"])
        self.assertEqual(result["gpu_power_limit_w"],300)
        self.assertFalse(result["reserved"])
        self.assertFalse(plan(devices,2,20000,299)["feasible"])
    def test_fail_closed(self):
        devices=[gpu("a","n1",temp=99),gpu("b","n1",available=False),gpu("c","n2",power=None)]
        self.assertFalse(plan(devices,1,100,1000)["feasible"])
        with self.assertRaises(ValueError):
            plan([gpu("a","n1"),gpu("a","n2")],1,100,1000)
    def test_energy(self):
        self.assertAlmostEqual(energy_kwh([(0,1000),(3600,1000)],3600),1)
        with self.assertRaises(ValueError):
            energy_kwh([(0,100),(61,100)])
        with self.assertRaises(ValueError):
            energy_kwh([(1,100),(1,100)])
if __name__=="__main__":
    unittest.main()

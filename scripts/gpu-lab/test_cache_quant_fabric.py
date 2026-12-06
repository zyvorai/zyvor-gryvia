import unittest
import tempfile
from pathlib import Path
from cache_int4 import quantize,dequantize
from cache_rdma_probe import inventory
from cache_fabric_plan import readiness
class Tests(unittest.TestCase):
    def test_quant(self):
        values=[-7.,-3.,0.,2.,7.]
        self.assertEqual(dequantize(quantize(values,4))[:4],values[:4])
        with self.assertRaises(ValueError):dequantize(quantize(values)[:-1])
    def test_probe(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"class/infiniband/mlx5_0/ports/1"
            p.mkdir(parents=True)
            (p/"state").write_text("4: ACTIVE")
            self.assertTrue(inventory(d)["rdma_active"])
            self.assertFalse(inventory(d)["transfer_verified"])
    def test_fabric(self):
        result=readiness({"numa":0},[{"name":"remote","numa":1,"active":True},{"name":"local","numa":0,"active":True}],True)
        self.assertEqual(result["preferred_nic"],"local")
        self.assertFalse(result["verified"])

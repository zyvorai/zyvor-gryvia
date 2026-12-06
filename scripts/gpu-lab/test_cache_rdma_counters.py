import unittest,tempfile
from pathlib import Path
from cache_rdma_counters import snapshot,summarize
class Tests(unittest.TestCase):
    def test_delta(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"class/infiniband/mlx5_0/ports/1/counters"
            p.mkdir(parents=True)
            f=p/"port_xmit_data";f.write_text("10")
            a=snapshot(d);f.write_text("30")
            r=summarize(a,snapshot(d))
            self.assertEqual(r["tx_bytes"],80)
            self.assertFalse(r["direct_path_verified"])
    def test_reset(self):
        r=summarize({"a":{"port_rcv_data":20}},{"a":{"port_rcv_data":1}})
        self.assertEqual(r["rx_bytes"],0)
        self.assertNotIn("port_rcv_data",r["ports"]["a"])

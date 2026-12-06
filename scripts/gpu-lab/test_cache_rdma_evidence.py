import unittest
from cache_rdma_evidence import assess
class Tests(unittest.TestCase):
    def test_traffic(self):
        self.assertTrue(assess({"tx_bytes":90,"rx_bytes":100},100)["traffic_consistent"])
        self.assertFalse(assess({"tx_bytes":90,"rx_bytes":1},100)["traffic_consistent"])
        self.assertFalse(assess({"tx_bytes":100,"rx_bytes":100},100)["direct_path_verified"])

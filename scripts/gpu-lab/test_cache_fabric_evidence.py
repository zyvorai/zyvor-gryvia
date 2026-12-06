import unittest
from cache_fabric_evidence import evaluate
class Tests(unittest.TestCase):
    def test_discovery_not_enough(self):
        self.assertFalse(evaluate({"gpu_roundtrip":True})["eligible_for_review"])
    def test_complete(self):
        r=evaluate(dict.fromkeys(("gpu_roundtrip","remote_peer","payload_verified","rdma_counter_delta","direct_path_verified"),True))
        self.assertTrue(r["eligible_for_review"])
        self.assertFalse(r["certified"])

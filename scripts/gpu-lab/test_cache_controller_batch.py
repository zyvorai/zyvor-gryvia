import unittest,hashlib
from types import SimpleNamespace
from cache_kube_eviction import evict
from cache_gpu_health_policy import evaluate
from cache_restore_execute import restore
from cache_metrics import Metrics
class Tests(unittest.TestCase):
    def test_eviction(self):
        api=SimpleNamespace(create_namespaced_pod_eviction=lambda *a:a)
        with self.assertRaises(PermissionError):evict(api,"ns","p","u")
        self.assertEqual(evict(api,"ns","p","u",approved=True)[2]["deleteOptions"]["preconditions"]["uid"],"u")
    def test_health(self):
        s=dict(timestamp=10,temperature=60,uncorrectable_ecc_delta=0,xid_delta=0)
        self.assertTrue(evaluate(s,11)["eligible"])
        self.assertFalse(evaluate(s,100)["eligible"])
    def test_restore(self):
        p={"blocks":[{"digest":hashlib.sha256(b"a").hexdigest(),"bytes":1}]}
        self.assertEqual(restore(p,lambda _:b"a",lambda x:x),[b"a"])
        with self.assertRaises(ValueError):restore(p,lambda _:b"b",lambda x:x)
    def test_metrics(self):
        m=Metrics();m.observe("restore",True,.1)
        self.assertIn("gryvia_operations_total",m.render())

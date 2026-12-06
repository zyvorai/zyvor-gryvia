import unittest
from types import SimpleNamespace
from cache_etcd_dispatch import dispatch
from cache_worker_failover import candidates
from cache_retry_policy import delay
from cache_engine_manifest import fingerprint
from cache_migration_manifest import plan
class Tests(unittest.TestCase):
    def test_dispatch(self):
        revoked=[]
        f=SimpleNamespace(acquire=lambda *a:("t",SimpleNamespace(revoke=lambda:revoked.append(True)),3),commit=lambda *a:True)
        self.assertEqual(dispatch(f,"t","r",lambda rev:b"ok")["status"],"committed")
        self.assertEqual(revoked,[True])
    def test_failover(self):
        self.assertEqual(candidates("r",["a","b","b"],["a"]),["b"])
    def test_retry(self):
        self.assertLessEqual(delay(100),30)
    def test_engine(self):
        args=("vllm","1","model","layout","float16",16,2)
        self.assertNotEqual(fingerprint(*args),fingerprint(*args[:-1],4))
    def test_migration(self):
        s=dict.fromkeys(("model","layout","dtype","engine_revision","parallelism"),"a")
        self.assertEqual(plan(s,s,[("a"*64,4096)])["bytes"],4096)
        with self.assertRaises(ValueError):plan(s,dict(s,dtype="b"),[])

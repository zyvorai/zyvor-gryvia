import unittest
from cache_model_key import key
from cache_eviction import eviction_plan,tier

class ModelPolicyTests(unittest.TestCase):
    def test_identity(self):
        args=dict(model_revision="m1",tokenizer_revision="t1",layout="paged",dtype="fp16",tokens=[1,2])
        self.assertNotEqual(key(**args),key(**args,adapter_revision="lora"))
        self.assertNotEqual(key(**args),key(**args,shard=1))
    def test_eviction(self):
        entries=[dict(key="p",bytes=100,touched=0,pinned=True),dict(key="a",bytes=20,touched=0),dict(key="b",bytes=20,touched=9,hits=10)]
        self.assertEqual(eviction_plan(entries,20,10)["victims"],["a"])
        self.assertFalse(eviction_plan(entries,100,10)["satisfied"])
        self.assertEqual(tier(10,{"gpu":12,"cpu":20},reserve=4),"cpu")

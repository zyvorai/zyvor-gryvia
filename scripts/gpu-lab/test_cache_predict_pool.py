import unittest
from cache_predict import Predictor
from cache_gpu_pool import Pool
try:
    import torch
except ImportError:
    torch=None
class PolicyTests(unittest.TestCase):
    def test_predict(self):
        p=Predictor(2,2)
        p.observe("a","b");p.observe("a","c");p.observe("a","b")
        self.assertEqual(p.predict("a"),["b","c"])
    @unittest.skipIf(torch is None or not torch.cuda.is_available(),"GPU unavailable")
    def test_pool(self):
        p=Pool(16)
        t=p.acquire("float32",[4])
        with self.assertRaises(MemoryError):p.acquire("float32",[4])
        t.fill_(3);p.release(t)
        u=p.acquire("float32",[4])
        self.assertEqual(u.sum().item(),0)
        p.release(u);p.trim()
        self.assertEqual(p.used,0)

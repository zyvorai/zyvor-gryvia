import unittest
import tempfile
from pathlib import Path
from cache_index import CacheIndex
from cache_torch import export_tensor,import_tensor
try:
    import torch
except ImportError:
    torch=None

class AdapterTests(unittest.TestCase):
    def test_index(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"index.db"
            i=CacheIndex(p,1)
            i["a"*64]="b"*64
            i.close()
            i=CacheIndex(p,1)
            try:
                self.assertEqual(i.get("a"*64),"b"*64)
                i["c"*64]="d"*64
                self.assertIsNone(i.get("a"*64))
            finally:i.close()
    @unittest.skipIf(torch is None,"optional PyTorch dependency")
    def test_cpu(self):
        t=torch.arange(8,dtype=torch.float16).reshape(2,4)
        self.assertTrue(torch.equal(t,import_tensor(*export_tensor(t))))
    @unittest.skipIf(torch is None or not torch.cuda.is_available(),"GPU unavailable")
    def test_gpu(self):
        t=torch.arange(8,dtype=torch.float16,device="cuda")
        self.assertTrue(torch.equal(t,import_tensor(*export_tensor(t),device="cuda",pinned=True)))

import unittest
from cache_download import Download
from cache_batch import prefetch
try:
    import torch
except ImportError:
    torch=None
class TransferTests(unittest.TestCase):
    @unittest.skipIf(torch is None or not torch.cuda.is_available(),"GPU unavailable")
    def test_download(self):
        t=torch.arange(8,dtype=torch.float32,device="cuda")
        with Download(t) as d:
            self.assertEqual(d.wait()[2],t.cpu().numpy().tobytes())
    def test_budget(self):
        class Runtime:
            def get(self,*args):return bytes(8)
        requests=[({"dtype":"float32"},[2])]*3
        self.assertEqual(len(prefetch(Runtime(),requests,{},0,max_bytes=8)),1)

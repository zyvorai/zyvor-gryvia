import unittest
try:
    import torch
except ImportError:
    torch=None
from cache_async import Upload

class AsyncTests(unittest.TestCase):
    @unittest.skipIf(torch is None or not torch.cuda.is_available(),"GPU unavailable")
    def test_upload(self):
        source=torch.arange(16,dtype=torch.float32)
        with Upload("float32",[16],source.numpy().tobytes()) as upload:
            self.assertTrue(torch.equal(upload.wait().cpu(),source))
            self.assertTrue(upload.ready())

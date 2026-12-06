import tempfile
import unittest
from cache_checkpoint import Checkpoints
from cache_checkpoint_replica import ReplicatedCheckpoint
from cache_inference_http import Inference
class Tests(unittest.TestCase):
    def test_recovery(self):
        class T:
            def put(self,data):self.data=data;return True
            def get(self,digest):return self.data
        with tempfile.TemporaryDirectory() as d:
            local=Checkpoints(d);c=ReplicatedCheckpoint(local,T(),bool)
            digest=c.save(b"state")
            (local.root/digest).unlink()
            self.assertEqual(c.load(digest),b"state")
    def test_origin(self):
        with self.assertRaises(ValueError):Inference("http://example.com","token")
        with self.assertRaises(ValueError):Inference("https://user@example.com","token")

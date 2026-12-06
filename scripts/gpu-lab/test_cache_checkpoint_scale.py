import tempfile
import unittest
from types import SimpleNamespace as NS
from cache_checkpoint import Checkpoints
from cache_scale_controller import reconcile
class Tests(unittest.TestCase):
    def test_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            c=Checkpoints(d)
            digest=c.save(b"state")
            self.assertEqual(c.load(digest),b"state")
            (c.root/digest).write_bytes(b"bad")
            with self.assertRaises(ValueError):c.load(digest)
    def test_scale(self):
        class API:
            def read_namespaced_deployment_scale(self,*args):return NS(spec=NS(replicas=1),metadata=NS(resource_version="7"))
            def patch_namespaced_deployment_scale(self,*args):self.patch=args[-1]
        api=API()
        self.assertEqual(reconcile(api,"ns","decode",dict(queued=10,active=2),slots=4)["desired"],4)
        self.assertEqual(api.patch["metadata"]["resourceVersion"],"7")

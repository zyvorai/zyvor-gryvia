import unittest
from cache_reconcile import reconcile_once

class ReconcileTests(unittest.TestCase):
    def test_limit_and_failure(self):
        def repair(cluster,digest,peers):
            if digest=="a":raise OSError()
            return {"digest":digest,"state":"acknowledged"}
        results=reconcile_once(None,[(x,{}) for x in "abc"],limit=2,repair_fn=repair)
        self.assertEqual([r["state"] for r in results],["error","acknowledged"])
if __name__=="__main__":unittest.main()

import tempfile
import unittest
from pathlib import Path
from capacity import Capacity
from market import Market
from runtime import render_job,memory_admission
from revenue import report

class MarketTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Capacity(Path(self.tmp.name)/'db')
        self.store.register_gpu('g',100,1000,10)
        self.store.register_tenant('t',100,1000)
        self.market=Market(self.store)
        self.market.publish('o','g',5,100)
    def test_purchase_shared_ledger(self):
        r=self.market.buy('a','t',50,500,10,20,5,0)
        self.assertEqual(r['rate'],5)
        self.assertEqual(self.market.buy('a','t',50,500,10,20,5,15),r)
        self.assertEqual(self.store.statement('t',10,20)['total_nanocurrency'],25000)
        with self.assertRaises(ValueError):
            self.store.reserve('b','t',60,600,10,20)
    def test_price_and_close(self):
        with self.assertRaises(ValueError): self.market.buy('a','t',50,500,10,20,4,0)
        self.market.close('o')
        self.assertEqual(self.market.quote(0),[])
        with self.assertRaises(ValueError): self.market.buy('a','t',50,500,10,20,5,0)
    def test_expiry_and_past(self):
        with self.assertRaises(ValueError): self.market.buy('a','t',50,500,10,101,5,0)
        with self.assertRaises(ValueError): self.market.buy('a','t',50,500,10,20,5,11)
    def test_conflict(self):
        self.market.buy('a','t',50,500,10,20,5,0)
        with self.assertRaises(ValueError): self.market.buy('a','t',49,500,10,20,5,0)

class RuntimeTest(unittest.TestCase):
    def test_job(self):
        job=render_job('tenant-a','job','repo/image@sha256:'+'a'*64,'node-a','nvidia.com/mig-1g.10gb',1,['python'])
        spec=job['spec']['template']['spec']
        self.assertFalse(spec['automountServiceAccountToken'])
        self.assertEqual(spec['containers'][0]['resources']['limits'],{'nvidia.com/mig-1g.10gb':1})
    def test_bad_image(self):
        with self.assertRaises(ValueError): render_job('tenant-a','job','repo/image:latest','node-a','nvidia.com/gpu',1,['python'])
    def test_memory(self):
        self.assertTrue(memory_admission(100,40,50,40,10)['admit'])
        self.assertFalse(memory_admission(100,40,50,41,10)['admit'])
    def test_revenue(self):
        self.assertEqual(report(100,50,1000,1200)['profit_nanocurrency'],-200)
        self.assertEqual(report(100,50,1000,1200)['utilization_basis_points'],5000)
        with self.assertRaises(ValueError): report(100,101,0,0)

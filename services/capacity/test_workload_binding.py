import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from capacity import Capacity
from federated import FederatedCapacity
from workload_binding import WorkloadBinding


class BindingTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.f=FederatedCapacity(self.store)
        self.b=WorkloadBinding(self.store)
        self.f.policy('alice',4,['eu'])
        self.f.policy('bob',4,['eu'])
        self.observe()
        self.f.reserve('alice','h',now=100,resource='nvidia.com/gpu',sku='H100',
                       count=2,memory=80000,start=110,end=160,max_charge=10000,
                       regions=[],datasets=['train'],exclude_clusters=[])
        self.b.node('cluster','pool','node-a')
        self.b.namespace('alice','cluster','alice-jobs')

    def observe(self,**kw):
        args=dict(cluster='cluster',pool='pool',region='eu',provider='onprem',
                  resource='nvidia.com/gpu',sku='H100',count=4,memory=80000,rate=1,
                  observed=100,ready=True,datasets=['train'],now=100)
        args.update(kw)
        self.f.observe(**args)

    def prepare(self,**kw):
        args=dict(image='example/image@sha256:'+'a'*64,command=['train'],now=110)
        args.update(kw)
        return self.b.prepare('alice','h',**args)

    def test_render_and_replay(self):
        a=self.prepare()
        b=self.prepare(now=111)
        self.assertEqual(a['fingerprint'],b['fingerprint'])
        self.assertEqual(a['manifest']['metadata']['name'],b['manifest']['metadata']['name'])
        self.assertEqual(a['manifest']['spec']['activeDeadlineSeconds'],50)
        self.assertEqual(b['manifest']['spec']['activeDeadlineSeconds'],49)
        spec=a['manifest']['spec']['template']['spec']
        self.assertEqual(spec['nodeSelector'],{'kubernetes.io/hostname':'node-a'})
        self.assertEqual(spec['containers'][0]['resources']['limits'],{'nvidia.com/gpu':2})
        self.assertEqual(a['not_after'],160)
        with self.assertRaises(ValueError):
            self.prepare(command=['different'])
        with self.assertRaises(ValueError):
            self.b.get('bob','h')

    def test_no_early_late_or_unpinned(self):
        for args in ({'now':109},{'now':160},{'image':'latest'},{'now':131}):
            with self.assertRaises(ValueError):
                self.prepare(**args)
        self.prepare()

    def test_fence_and_reduced_inventory(self):
        self.prepare()
        self.observe(count=1,observed=112,now=112)
        with self.assertRaises(ValueError):
            self.prepare(now=112)
        self.observe(count=4,observed=113,now=113)
        with self.store.tx() as c:
            c.execute('INSERT INTO federation_pool_fence VALUES (?,?)',('cluster','pool'))
        with self.assertRaises(ValueError):
            self.prepare(now=113)

    def test_dataset_disappearance(self):
        self.observe(datasets=[],observed=111,now=111)
        with self.assertRaises(ValueError):
            self.prepare(now=111)

    def test_receipts_and_no_second_workload(self):
        a=self.prepare()
        self.assertEqual(self.b.submitted('alice','h',uid='uid',fingerprint=a['fingerprint'])['state'],'submitted')
        with self.assertRaises(ValueError):
            self.prepare()
        with self.assertRaises(ValueError):
            self.b.submitted('alice','h',uid='different',fingerprint=a['fingerprint'])
        with self.assertRaises(ValueError):
            self.b.finished('alice','h',uid='uid',confirmed_no_workloads=False)
        self.assertEqual(self.b.finished('alice','h',uid='uid',confirmed_no_workloads=True)['state'],'finished')
        self.assertEqual(self.b.submitted('alice','h',uid='uid',fingerprint=a['fingerprint'])['state'],'finished')
        with self.assertRaises(ValueError):
            self.prepare()

    def test_concurrent_conflicting_claim(self):
        def attempt(i):
            try:
                return self.prepare(command=['train',str(i)])
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=4) as ex:
            results=list(ex.map(attempt,range(4)))
        self.assertEqual(sum(x is not None for x in results),1)

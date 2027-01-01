import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from capacity import Capacity
from federated import FederatedCapacity


class FederationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Capacity(Path(self.tmp.name)/'db')
        self.f = FederatedCapacity(self.store)
        self.f.policy('alice', 4, ['eu','india'])
        self.f.policy('bob', 10, ['eu'])
        self.observe('c1', 'eu', rate=10)
        self.observe('c2', 'india', rate=20)
        self.observe('c3', 'us', rate=1)

    def observe(self, cluster, region, **kw):
        args = dict(cluster=cluster, pool='p1', region=region, provider='cloud',
                    resource='nvidia.com/gpu', sku='H100', count=4, memory=81920,
                    rate=10, observed=100, ready=True, datasets=['training'], now=100)
        args.update(kw)
        self.f.observe(**args)

    def req(self, **kw):
        args = dict(resource='nvidia.com/gpu', sku='H100', count=2, memory=80000,
                    start=120, end=220, max_charge=100000, regions=[],
                    datasets=['training'], exclude_clusters=[], now=100)
        args.update(kw)
        return args

    def test_cost_and_sovereignty(self):
        r = self.f.plan('alice', **self.req())
        self.assertEqual([p['cluster'] for p in r['candidates']], ['c1','c2'])
        self.assertEqual(r['candidates'][0]['charge_microcurrency'],2000)
        self.assertEqual(self.f.plan('bob', **self.req(regions=['india']))['candidates'], [])

    def test_isolation_exact_shape_and_locality(self):
        for request in (self.req(sku='A100'),self.req(memory=90000),
                        self.req(resource='nvidia.com/mig-1g.10gb'), self.req(datasets=['missing']),
                        self.req(max_charge=1999), self.req(count=5)):
            self.assertEqual(self.f.plan('alice', **request)['candidates'], [])

    def test_failover_preview(self):
        self.assertEqual(self.f.plan('alice',**self.req(exclude_clusters=['c1']))['candidates'][0]['cluster'],'c2')
        self.observe('c1','eu',observed=101,now=101,ready=False)
        self.assertEqual(self.f.reserve('alice','a',**self.req(now=101))['cluster'],'c2')

    def test_freshness_and_replay(self):
        self.assertEqual(self.f.plan('alice',**self.req(now=131,start=140))['candidates'],[])
        with self.assertRaises(ValueError):
            self.observe('c1','eu',observed=99)
        with self.assertRaises(ValueError):
            self.observe('c1','eu',rate=30)
        with self.assertRaises(ValueError):
            self.observe('c1','india',observed=101,now=101)

    def test_atomic_hold_and_price_snapshot(self):
        a = self.f.reserve('alice','a',**self.req())
        self.observe('c1','eu',rate=50,observed=101,now=101)
        self.assertEqual(self.f.reserve('alice','a',**self.req(now=130)),a)
        self.assertEqual(a['charge_microcurrency'],2000)
        with self.assertRaises(ValueError):
            self.f.reserve('alice','a',**self.req(count=3))
        self.assertEqual(self.f.get('alice','a'),a)
        with self.assertRaises(ValueError):
            self.f.get('bob','a')

    def test_half_open_windows_and_quota(self):
        self.f.reserve('alice','a',**self.req(count=4))
        self.assertEqual(self.f.plan('alice',**self.req())['reason'],'tenant_quota')
        b = self.f.reserve('alice','b',**self.req(start=220,end=320,count=4))
        self.assertEqual(b['cluster'],'c1')
        self.assertEqual(self.f.plan('bob',**self.req())['candidates'],[])

    def test_nonoverlapping_holds_not_summed(self):
        self.f.reserve('alice','a',**self.req(start=120,end=130))
        self.f.reserve('alice','b',**self.req(start=130,end=140))
        self.assertEqual(self.f.reserve('alice','c',**self.req(start=120,end=140))['cluster'],'c1')

    def test_concurrent_admission(self):
        def reserve(i):
            try:
                return self.f.reserve('bob',str(i),**self.req(count=1))
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(reserve,range(12)))
        self.assertEqual(sum(r is not None for r in results),4)

    def test_cancel_and_no_resurrection(self):
        self.f.reserve('alice','a',**self.req(count=4))
        cancelled = self.f.cancel('alice','a',now=119)
        self.assertEqual(cancelled['state'],'cancelled')
        self.assertEqual(self.f.cancel('alice','a',now=130),cancelled)
        self.assertEqual(self.f.reserve('alice','a',**self.req(count=4)),cancelled)
        self.f.reserve('alice','b',**self.req(count=4))
        with self.assertRaises(ValueError):
            self.f.cancel('alice','b',now=120)

    def test_capacity_reduction_does_not_erase_hold(self):
        a = self.f.reserve('alice','a',**self.req(count=4))
        self.observe('c1','eu',count=1,observed=101,now=101)
        self.assertEqual(self.f.get('alice','a'),a)
        self.assertEqual(self.f.plan('bob',**self.req(now=101))['candidates'],[])

    def test_persistence(self):
        a = self.f.reserve('alice','a',**self.req())
        self.assertEqual(FederatedCapacity(Capacity(self.store.path)).get('alice','a'),a)

    def test_validation(self):
        for request in (self.req(count=True),self.req(start=99),self.req(end=120),
                        self.req(regions='eu'),self.req(max_charge=-1)):
            with self.assertRaises(ValueError):
                self.f.plan('alice',**request)

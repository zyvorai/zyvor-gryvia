import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bursting import Bursting
from capacity import Capacity
from federated import FederatedCapacity


class BurstTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Capacity(Path(self.tmp.name)/'db')
        self.f=FederatedCapacity(self.store)
        self.b=Bursting(self.store)
        for t in ('alice','bob'):
            self.f.policy(t,4,['eu'])
        self.offer('regular')
        self.offer('spot',rate=2,spot=True)
        self.offer('foreign',region='us',rate=1)

    def offer(self,id,**kwargs):
        args=dict(id=id,provider='cloud',region='eu',resource='nvidia.com/gpu',
                  sku='H100',memory=80000,rate=10,max_count=4,lead=60,
                  spot=False,datasets=['train'])
        args.update(kwargs)
        self.b.offer(**args)

    def req(self,**kwargs):
        args=dict(resource='nvidia.com/gpu',sku='H100',count=4,memory=80000,
                  start=200,end=300,max_charge=10000,regions=[],datasets=['train'],
                  exclude_clusters=[],allow_spot=False,now=100)
        args.update(kwargs)
        return args

    def local(self,**kwargs):
        r=self.req(**kwargs)
        r.pop('allow_spot')
        return r

    def ready(self,id='a',**kwargs):
        params=dict(instance='cloud-instance-'+id,cluster='cluster-'+id,pool='pool',observed=170,now=170)
        params.update(kwargs)
        return self.b.ready('alice',id,**params)

    def test_forecast_budget_locality_and_lead(self):
        p=self.b.forecast('alice',**self.req())
        self.assertEqual(p['deficit'],4)
        self.assertEqual([x['offer'] for x in p['offers']],['regular'])
        self.assertEqual(p['offers'][0]['estimated_charge'],8000)
        self.assertEqual(self.b.forecast('alice',**self.req(allow_spot=True))['offers'][0]['offer'],'spot')
        for r in (self.req(max_charge=10),self.req(start=150),self.req(datasets=['missing']),
                  self.req(regions=['us']),self.req(count=5)):
            self.assertFalse(self.b.forecast('alice',**r)['offers'])

    def test_local_deficit_full_gang(self):
        self.f.observe('local','p','eu','onprem','nvidia.com/gpu','H100',2,80000,5,100,True,['train'],100)
        forecast=self.b.forecast('alice',**self.req())
        self.assertEqual(forecast['deficit'],2)
        self.assertEqual(forecast['offers'][0]['count'],4)
        self.assertFalse(self.b.forecast('alice',**self.req(count=2))['offers'])

    def test_command_replay_persistence_and_quota(self):
        r=self.b.create('alice','a',**self.req())
        self.assertEqual(r,self.b.create('alice','a',**self.req(now=101)))
        with self.assertRaises(ValueError):
            self.b.create('alice','a',**self.req(count=3))
        with self.assertRaises(ValueError):
            self.b.create('alice','second',**self.req())
        with self.assertRaises(ValueError):
            self.b.create('bob','a',**self.req())
        self.assertEqual(self.b.commands(now=100),Bursting(Capacity(self.store.path)).commands(now=100))
        self.assertEqual(self.b.commands(now=100)[0]['action'],'provision')

    def test_ready_scoped_pool_and_reservation_window(self):
        self.b.create('alice','a',**self.req())
        r=self.ready()
        self.assertEqual(r['state'],'ready')
        self.assertEqual(self.ready(),r)
        self.assertFalse(self.b.commands(now=100))
        args=self.local(now=170)
        self.assertFalse(self.f.plan('bob',**args)['candidates'])
        self.assertFalse(self.f.plan('alice',**self.local(now=170,end=301))['candidates'])
        self.assertEqual(self.f.reserve('alice','lease',**args)['cluster'],'cluster-a')
        self.assertFalse(self.b.forecast('alice',**self.req(now=170))['offers'])

    def test_interruption_fencing_and_safe_termination(self):
        self.b.create('alice','a',**self.req())
        self.ready()
        self.f.reserve('alice','lease',**self.local(now=170,count=2))
        self.b.drain('alice','a',now=180,notice_deadline=190)
        r=self.b.drain('alice','a',now=181,notice_deadline=199)
        self.assertEqual(r['notice_deadline'],190)
        self.assertEqual(self.b.commands(now=100)[0]['action'],'checkpoint-and-drain')
        # Refreshing device inventory cannot lift the persistent fence.
        self.f.observe('cluster-a','pool','eu','cloud','nvidia.com/gpu','H100',4,80000,10,182,True,['train'],182)
        self.assertFalse(self.f.plan('alice',**self.local(now=182,count=2))['candidates'])
        with self.assertRaises(ValueError):
            self.b.drained('alice','a',confirmed_no_workloads=True,now=190)
        with self.assertRaises(ValueError):
            self.b.drained('alice','a',confirmed_no_workloads=False,now=300)
        self.assertEqual(self.b.drained('alice','a',confirmed_no_workloads=True,now=300)['state'],'terminating')
        self.assertEqual(self.b.commands(now=100)[0]['action'],'terminate')
        with self.assertRaises(ValueError):
            self.b.terminated('alice','a',instance='wrong',confirmed_absent=True,now=301)
        self.assertEqual(self.b.terminated('alice','a',instance='cloud-instance-a',confirmed_absent=True,now=301)['state'],'terminated')
        self.assertFalse(self.b.commands(now=100))

    def test_reclaim_and_late_ready(self):
        self.b.create('alice','a',**self.req())
        self.ready()
        self.assertFalse(self.b.reclaim(now=299))
        self.assertEqual(len(self.b.reclaim(now=300)),1)
        self.assertFalse(self.b.reclaim(now=301))
        self.b.drained('alice','a',confirmed_no_workloads=True,now=301)
        self.b.terminated('alice','a',instance='cloud-instance-a',confirmed_absent=True,now=301)
        self.b.create('alice','b',**self.req(now=400,start=500,end=600))
        self.assertEqual(self.ready('b',now=610,observed=610)['state'],'draining')

    def test_confirmed_failure_and_partial_allocation(self):
        self.b.create('alice','a',**self.req())
        with self.assertRaises(ValueError):
            self.b.failed('alice','a',confirmed_no_allocation=False,now=101)
        self.b.failed('alice','a',confirmed_no_allocation=True,now=101)
        self.b.create('alice','b',**self.req(now=102))
        self.b.allocated_unready('alice','b',instance='partial',now=103)
        with self.assertRaises(ValueError):
            self.b.failed('alice','b',confirmed_no_allocation=True,now=104)
        self.b.drained('alice','b',confirmed_no_workloads=True,now=105)
        self.b.terminated('alice','b',instance='partial',confirmed_absent=True,now=106)
        self.assertFalse(self.b.commands(now=100))

    def test_atomic_offer_capacity(self):
        def create(t):
            try:
                return self.b.create(t,'a',**self.req())
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(create,['alice','bob']))
        self.assertEqual(sum(x is not None for x in results),1)

    def test_identity_and_stale_report(self):
        self.b.create('alice','a',**self.req())
        with self.assertRaises(ValueError):
            self.ready(observed=100)
        self.f.observe('cluster-a','pool','eu','cloud','nvidia.com/gpu','H100',4,80000,10,170,True,['train'],170)
        with self.assertRaises(ValueError):
            self.ready()
        self.assertEqual(self.b.get('alice','a')['state'],'pending')
        with self.assertRaises(ValueError):
            self.b.get('bob','a')

    def test_retire_and_late_command(self):
        self.b.create('alice','a',**self.req())
        fresh=self.b.commands(now=120)[0]
        late=self.b.commands(now=141)[0]
        self.assertTrue(fresh['allow_create'])
        self.assertFalse(late['allow_create'])
        self.assertEqual(fresh['command_id'],late['command_id'])
        self.b.retire('regular')
        self.assertFalse(self.b.forecast('bob',**self.req())['offers'])
        self.assertEqual(self.b.commands(now=142,action='provision')[0]['command_id'],fresh['command_id'])
        self.assertFalse(self.b.commands(now=142,action='terminate'))

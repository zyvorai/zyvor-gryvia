import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bursting import Bursting
from capacity import Capacity
from standby import Standby
from workload_binding import WorkloadBinding


class StandbyTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store);self.f=self.b.federation
        self.f.policy('alice',2,['eu'])
        self.f.policy('bob',2,['eu'])
        self.b.offer('spot','aws','eu','nvidia.com/gpu','H100',80000,1,2,20,True,['train'])
        self.b.create('alice','source-burst',allow_spot=True,now=100,**self.request(start=130,end=500))
        self.b.ready('alice','source-burst',instance='old-instance',cluster='source',pool='source-pool',observed=120,now=120)
        self.binding=WorkloadBinding(self.store)
        self.binding.node('source','source-pool','source-node')
        self.binding.namespace('alice','source','alice')
        self.f.reserve('alice','old',now=120,**self.request(start=130,end=500))
        self.b.offer('same','aws','eu','nvidia.com/gpu','H100',80000,2,4,20,False,['train'])
        self.b.offer('diverse','gcp','eu','nvidia.com/gpu','H100',80000,3,4,25,False,['train'])
        self.b.offer('cheap-spot','azure','eu','nvidia.com/gpu','H100',80000,0,4,20,True,['train'])
        self.s=Standby(self.store)
        self.s.limit('alice',extra_gpus=2,max_charge=5000)
        self.s.arm('alice','old','source-burst',providers=['aws','gcp','azure'],
                   offer_ids=['same','diverse','cheap-spot'],max_charge=5000,risk_bps=8000,max_age=30,max_lead=80,now=140)

    def request(self,**kwargs):
        req=dict(resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,start=140,end=500,
                 max_charge=10000,regions=[],datasets=['train'],exclude_clusters=[])
        req.update(kwargs);return req

    def signal(self,risk=9000,observed=140,now=140):
        self.s.signal('alice','old',observed=observed,risk_bps=risk,reference='risk',now=now)

    def provision(self):
        self.signal()
        result=self.s.tick(now=140)[0]
        self.assertEqual(result['state'],'pending')
        self.assertEqual(result['offer'],'diverse')
        return result['intent']

    def ready(self,intent,now=155):
        return self.b.ready('alice',intent,instance='new-instance',cluster='dest',pool='new-pool',
                            observed=now,now=now,node='gpu-node',node_uid='uid',provider_id='gce://proj/zone/node')

    def test_proactive_diverse_offer_and_replay(self):
        self.assertEqual(self.s.tick(now=140)[0]['reason'],'no_fresh_high_risk_signal')
        self.signal(1000)
        self.assertEqual(self.s.tick(now=140)[0]['reason'],'no_fresh_high_risk_signal')
        self.signal(observed=141,now=141)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.s.tick(now=141)[0],range(4)))
        self.assertEqual(len({x['intent'] for x in results}),1)
        intent=results[0]['intent']
        command=self.b.commands(now=145,action='provision')[0]
        self.assertEqual(command['id'],intent)
        self.assertTrue(command['allow_create'])
        self.assertEqual(command['spot'],0)
        self.assertEqual(self.f.get('alice','old')['state'],'held')
        self.assertEqual(self.s.status()[0]['state'],'pending')

    def test_warm_pool_isolated_even_from_source_tenant(self):
        intent=self.provision()
        self.ready(intent)
        self.binding.namespace('alice','dest','alice')
        with self.store.tx() as c:
            req=self.request(start=155,exclude_clusters=['source'])
            self.assertFalse(self.f._plan(c,'alice',req,155,30,hypothetical_release='old')['candidates'])
            self.assertFalse(self.f._plan(c,'alice',req,155,30,hypothetical_release='old',recovery_source='wrong')['candidates'])
            self.assertEqual(self.f._plan(c,'alice',req,155,30,hypothetical_release='old',recovery_source='old')['candidates'][0]['pool'],'new-pool')
        self.assertFalse(self.f.plan('bob',now=155,**self.request(start=155))['candidates'])

    def test_disarm_pending_and_late_allocation_fenced(self):
        intent=self.provision()
        self.s.disarm('alice','old',now=142)
        self.assertFalse(self.b.allow_create('alice',intent,now=143))
        self.assertFalse(self.b.commands(now=143,action='provision')[0]['allow_create'])
        self.assertEqual(self.ready(intent)['state'],'draining')
        with self.store.tx() as c:
            self.assertTrue(self.f.blocked(c,'dest','new-pool'))

    def test_stale_signal_and_existing_capacity(self):
        self.signal()
        self.assertEqual(self.s.tick(now=171)[0]['reason'],'no_fresh_high_risk_signal')
        self.signal(observed=172,now=172)
        self.f.observe('alternative','p','eu','onprem','nvidia.com/gpu','H100',2,80000,1,172,True,['train'],172)
        self.binding.node('alternative','p','node')
        self.binding.namespace('alice','alternative','alice')
        self.assertEqual(self.s.tick(now=172)[0]['reason'],'mapped_capacity_available')

    def test_draining_source_triggers_without_risk_signal(self):
        self.b.drain('alice','source-burst',now=141)
        self.assertEqual(self.s.tick(now=141)[0]['state'],'pending')

    def test_budget_blocks_new_intent(self):
        with self.store.tx() as c:
            # Restrict the already-established admin budget prior to scheduling
            # to exercise the aggregate accounting boundary.
            c.execute("UPDATE standby_limit SET charge='1' WHERE tenant='alice'")
        self.signal()
        self.assertEqual(self.s.tick(now=140)[0]['reason'],'no_feasible_standby_offer')
        self.assertEqual(self.b.commands(now=140,action='provision'),[])

    def test_unused_standby_reclaimed_when_source_recovered_elsewhere(self):
        intent=self.provision()
        self.ready(intent)
        with self.store.tx() as c:
            c.execute("UPDATE federation_hold SET state='recovered' WHERE tenant='alice' AND id='old'")
        self.b.reclaim(now=160)
        self.assertEqual(self.b.get('alice',intent)['state'],'draining')

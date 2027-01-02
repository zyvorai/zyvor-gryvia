import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from decimal import Decimal

from bursting import Bursting
from capacity import Capacity
from cloud_quotes import CloudQuotes
from cloud_supply import Supply
from procurement import Procurement
from burst_worker import BurstWorker, AdapterError

NOW=1700000100


class FakeAdapter:
    def __init__(self):
        self.result={'status':'pending'};self.calls=[]
    def reconcile(self,command):
        self.calls.append(command)
        if isinstance(self.result,Exception): raise self.result
        return dict(self.result,command_id=command['command_id'])


class ProcurementTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store)
        self.b.federation.policy('alice',32,['eu','us'])
        self.b.federation.policy('bob',32,['eu','us'])
        self.prices=CloudQuotes(self.store,{p:lambda s,t:(t-1,Decimal('3.6')) for p in ('aws','azure')})
        self.used=0
        def collect(spec,now):
            return dict(marketed=True,quotas=[dict(scope='region',metric='cores',per_instance=4,limit=32,used=self.used)])
        self.s=Supply(self.store,{'aws':collect,'azure':collect})
        self.p=Procurement(self.store)
        self.p.limit('alice',max_gpus=8,max_charge=400000)
        self.p.limit('bob',max_gpus=8,max_charge=400000)
        for offer,provider,region,rate in [('a','aws','eu',100),('b','azure','us',400),('c','azure','us',500)]:
            self.b.offer(offer,provider,region,'nvidia.com/gpu','H100',80000,rate,16,10,False,[])
            price=dict(provider=provider,region=region,sku='H100',memory=80000,spot=False,gpu_count=4,
                        currency='USD',cloud_region=region+'-1',zone=region+'-1a',instance='machine')
            self.prices.pin(offer,spec=price)
            self.s.pin(offer,spec=dict(provider=provider,spot=False,gpu_count=4,cloud_region=region+'-1',
                       zone=region+'-1a',instance='machine',account='account',
                       quotas=[dict(scope='region',metric='cores',per_instance=4)]))
            self.prices.sample(offer,now=NOW)
            self.s.sample(offer,now=NOW)
            for i in range(3):
                self.s.attest(offer,observed=NOW-60+i*30,instances=3,reference=f'evidence-{i}',now=NOW)

    def req(self,**changes):
        r=dict(resource='nvidia.com/gpu',sku='H100',count=4,memory=80000,start=NOW+30,end=NOW+100,
               max_charge=400000,regions=[],datasets=[],exclude_clusters=[],allow_spot=False)
        r.update(changes);return r

    def arm(self,job='job',tenant='alice',**changes):
        args=dict(request=self.req(),offers=['a','b','c'],activate_at=NOW,now=NOW)
        args.update(changes);self.p.arm(tenant,job,**args)

    def tick(self,now=NOW):
        return self.p.tick(now=now)['results']

    def ready(self,now=NOW):
        return dict(status='ready',instance='instance-a',cluster='cluster-a',pool='pool-a',observed=now,
                    provider='aws',region='eu',resource='nvidia.com/gpu',sku='H100',count=4,memory=80000,
                    exclusive=True,datasets=[])

    def test_atomic_budget_and_concurrent_idempotency(self):
        self.arm()
        with ThreadPoolExecutor(max_workers=2) as e:
            results=list(e.map(lambda _:self.tick(),range(2)))
        self.assertEqual(results[0][0]['intent'],results[1][0]['intent'])
        status=self.p.status('alice','job')
        self.assertEqual(len(status['attempts']),1)
        self.assertEqual(status['committed_charge'],100000)
        self.assertEqual(status['attempts'][0]['offer'],'a')

    def test_estimate_budget_cumulative_no_refund(self):
        self.arm(request=self.req(max_charge=200000))
        first=self.tick()[0]
        self.b.failed('alice',first['intent'],confirmed_no_allocation=True,now=NOW+1)
        r=self.tick(NOW+1)[0]
        self.assertEqual(r['state'],'waiting')
        self.assertEqual(self.p.status('alice','job')['committed_charge'],100000)

    def test_confirmed_failure_failover_only(self):
        self.arm()
        first=self.tick()[0]
        adapter=FakeAdapter();adapter.result=AdapterError('unknown provider outcome')
        worker=BurstWorker(self.b,{'aws':adapter},clock=lambda:NOW)
        self.assertEqual(worker.tick()['retry'],1)
        self.assertEqual(self.tick()[0]['intent'],first['intent'])
        self.b.failed('alice',first['intent'],confirmed_no_allocation=True,now=NOW+1)
        second=self.tick(NOW+1)[0]
        self.assertEqual(second['offer'],'b')
        self.assertNotEqual(second['intent'],first['intent'])
        self.assertEqual(len(self.p.status('alice','job')['attempts']),2)

    def test_cancellation_pending_guard_and_late_ready(self):
        self.arm();first=self.tick()[0]
        self.assertTrue(self.b.allow_create('alice',first['intent'],now=NOW))
        self.p.cancel('alice','job',now=NOW+1)
        self.assertFalse(self.b.allow_create('alice',first['intent'],now=NOW+1))
        self.assertFalse(self.b.commands(now=NOW+1)[0]['allow_create'])
        self.assertEqual(self.b.get('alice',first['intent'])['state'],'pending')
        # Existing provider allocation can still report ready but must be fenced.
        adapter=FakeAdapter();adapter.result=self.ready(NOW+1)
        worker=BurstWorker(self.b,{'aws':adapter},clock=lambda:NOW+1)
        self.assertEqual(worker.tick()['applied'],1)
        self.assertEqual(self.b.get('alice',first['intent'])['state'],'draining')
        self.assertFalse(adapter.calls[-1]['allow_create'])

    def test_new_observation_revokes_launch_not_reconciliation(self):
        self.arm();first=self.tick()[0]
        self.prices.sample('a',now=NOW+1)
        self.assertFalse(self.b.allow_create('alice',first['intent'],now=NOW+1))
        self.assertEqual(self.b.get('alice',first['intent'])['state'],'pending')

    def test_demand_prewarm_and_revocation(self):
        self.arm(mode='demand')
        self.assertEqual(self.tick()[0]['reason'],'no_fresh_demand')
        self.p.demand('alice','job',observed=NOW,gpus=4,reference='prediction',now=NOW)
        first=self.tick()[0]
        self.assertTrue(self.b.allow_create('alice',first['intent'],now=NOW))
        self.p.demand('alice','job',observed=NOW+1,gpus=0,reference='withdrawal',now=NOW+1)
        self.assertFalse(self.b.allow_create('alice',first['intent'],now=NOW+1))

    def test_activation_and_source_diversity(self):
        self.arm(activate_at=NOW+2,primary='a',diversity='provider')
        self.assertEqual(self.tick()[0]['reason'],'activation_window')
        self.assertEqual(self.tick(NOW+2)[0]['offer'],'b')

    def test_quota_shared_pending_reservation(self):
        # Two Azure offerings share the same account, region and metric.
        self.used=28
        for offer in ('b','c'): self.s.sample(offer,now=NOW+1)
        self.arm('one',offers=['b']);self.arm('two',tenant='bob',offers=['c'])
        r=self.tick(NOW+1)
        self.assertEqual(r[0]['state'],'pending')
        self.assertEqual(r[1]['reason'],'no_verified_offer_within_budget')

    def test_expiry_and_tracked_cleanup(self):
        self.arm();first=self.tick()[0]
        adapter=FakeAdapter();adapter.result=self.ready()
        worker=BurstWorker(self.b,{'aws':adapter},clock=lambda:NOW)
        self.assertEqual(worker.tick()['applied'],1)
        self.assertEqual(self.b.get('alice',first['intent'])['state'],'ready')
        self.tick(NOW+101)
        self.assertEqual(self.b.get('alice',first['intent'])['state'],'draining')
        self.b.drained('alice',first['intent'],confirmed_no_workloads=True,now=NOW+102)
        self.b.terminated('alice',first['intent'],instance='instance-a',confirmed_absent=True,now=NOW+103)
        self.assertEqual(self.tick(NOW+104)[0]['state'],'completed')

    def test_invalid_shape_budget_and_pagination(self):
        with self.assertRaises(ValueError): self.arm(request=self.req(count=8))
        with self.assertRaises(ValueError): self.arm(request=self.req(max_charge=400001))
        self.arm('one');self.arm('two')
        page=self.p.tick(now=NOW,limit=1)
        self.assertEqual(page['next_after'],['alice','one'])
        page=self.p.tick(now=NOW,limit=1,after=page['next_after'])
        self.assertIsNone(page['next_after'])


if __name__=='__main__': unittest.main()

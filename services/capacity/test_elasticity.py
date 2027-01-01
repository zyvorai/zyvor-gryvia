import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from capacity import Capacity
from elasticity import Elasticity
from federated import FederatedCapacity


class ElasticityTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.f=FederatedCapacity(self.store)
        self.f.policy('alice',32,['eu'])
        self.f.policy('bob',32,['eu'])
        self.e=Elasticity(self.store)
        self.b=self.e.bursting
        self.b.offer('offer','aws','eu','nvidia.com/gpu','H100',80000,1,32,10,False,['train'])
        self.policy()

    def policy(self,profile='train',**kw):
        args=dict(resource='nvidia.com/gpu',sku='H100',memory=80000,regions=[],datasets=['train'],
                  exclude_clusters=[],allow_spot=False,minimum=1,maximum=16,period=10,
                  points=6,lead=10,duration=100,headroom_bps=0,cooldown=60,max_charge=100000,
                  elastic=True)
        args.update(kw)
        self.e.policy('alice',profile,**args)

    def samples(self,values,allocated=1,profile='train',start=100):
        for i,v in enumerate(values):
            a=allocated[i] if isinstance(allocated,list) else allocated
            at=start+10*i
            self.e.sample('alice',profile,observed=at,demand=v,allocated=a,now=at)

    def forecast(self,now=150,profile='train'):
        return self.e.forecast('alice',profile,now=now)

    def test_insufficient_gap_and_stale(self):
        self.samples([1,2,3,4,5])
        self.assertEqual(self.forecast()['reason'],'insufficient_history')
        self.samples([6],start=160)
        self.assertEqual(self.forecast(now=160)['reason'],'gapped_history')
        self.assertEqual(self.forecast(now=180)['reason'],'stale_history')

    def test_trend_and_approval_replay(self):
        self.samples([1,2,2,3,4,4])
        plan=self.forecast()
        self.assertEqual(plan['forecast'],6)
        self.assertTrue(plan['approval_allowed'])
        self.assertEqual(plan['request']['start'],180)
        self.assertEqual(plan['request']['count'],6)
        self.assertEqual(plan['proposal'],self.forecast(now=151)['proposal'])
        result=self.e.approve('alice','train',plan['proposal'],now=151)
        self.assertEqual(result['count'],6)
        self.assertEqual(result,self.e.approve('alice','train',plan['proposal'],now=300))
        self.assertEqual(self.b.commands(now=151)[0]['id'],result['id'])

    def test_concurrent_approve_idempotency(self):
        self.samples([4]*6)
        proposal=self.forecast()['proposal']
        with ThreadPoolExecutor(max_workers=4) as ex:
            values=list(ex.map(lambda _:self.e.approve('alice','train',proposal,now=150),range(4)))
        self.assertEqual(len({r['id'] for r in values}),1)
        self.assertEqual(len(self.b.commands(now=150)),1)

    def test_new_sample_invalidates_proposal(self):
        self.samples([4]*6)
        proposal=self.forecast()['proposal']
        self.samples([5],start=160)
        with self.assertRaises(ValueError):
            self.e.approve('alice','train',proposal,now=160)

    def test_cooldown(self):
        self.samples([4]*6)
        self.e.approve('alice','train',self.forecast()['proposal'],now=150)
        self.samples([5],start=160)
        plan=self.forecast(now=160)
        self.assertEqual(plan['reason'],'cooldown')
        self.assertFalse(plan['approval_allowed'])
        with self.assertRaises(ValueError):
            self.e.approve('alice','train',plan['proposal'],now=160)

    def test_cap_and_headroom(self):
        self.samples([10,10,10,20,20,20])
        self.assertEqual(self.forecast()['reason'],'policy_maximum_exceeded')
        self.policy('headroom',headroom_bps=2500)
        self.samples([4]*6,profile='headroom')
        self.assertEqual(self.forecast(profile='headroom')['forecast'],5)

    def test_downsize_requires_opt_in_and_stability(self):
        self.samples([1]*6,allocated=4)
        plan=self.forecast()
        self.assertEqual(plan['direction'],'downsize')
        self.assertTrue(plan['checkpoint_required'])
        self.assertFalse(plan['offers'])
        self.policy('fixed',elastic=False)
        self.samples([1]*6,allocated=4,profile='fixed')
        self.assertEqual(self.forecast(profile='fixed')['direction'],'hold')
        self.policy('unstable')
        self.samples([1]*6,allocated=[4,4,4,4,3,4],profile='unstable')
        self.assertEqual(self.forecast(profile='unstable')['direction'],'hold')

    def test_existing_capacity_no_burst(self):
        self.samples([4]*6)
        self.f.observe('local','p','eu','onprem','nvidia.com/gpu','H100',4,80000,1,150,True,['train'],150)
        self.assertEqual(self.forecast()['reason'],'capacity_available')
        self.assertFalse(self.forecast()['approval_allowed'])

    def test_policy_budget_and_sovereignty(self):
        self.policy('small',max_charge=1)
        self.samples([4]*6,profile='small')
        self.assertFalse(self.forecast(profile='small')['approval_allowed'])
        self.policy('foreign',regions=['us'])
        self.samples([4]*6,profile='foreign')
        self.assertFalse(self.forecast(profile='foreign')['approval_allowed'])

    def test_sample_validation_and_isolation(self):
        self.samples([2])
        self.samples([2])
        for args in (dict(observed=100,demand=3,allocated=1,now=100),
                     dict(observed=101,demand=3,allocated=1,now=101),
                     dict(observed=110,demand=True,allocated=1,now=110),
                     dict(observed=110,demand=3,allocated=1,now=109)):
            with self.assertRaises(ValueError):
                self.e.sample('alice','train',**args)
        with self.assertRaises(ValueError):
            self.e.forecast('bob','train',now=100)

    def bench(self,count,throughput,**kw):
        args=dict(count=count,throughput=throughput,latency=10,peak_memory=50000,
                  device_memory=80000,duration=120,success=True)
        args.update(kw)
        for t in (100,110,120):
            self.e.benchmark('alice','train',observed=t,now=t,**args)

    def rightsize(self,now=150):
        return self.e.rightsize('alice','train',current=4,min_throughput=100,
                                max_latency=20,max_memory_bps=8000,now=now)

    def test_benchmark_rightsizing(self):
        self.bench(4,200)
        self.bench(2,150)
        self.bench(1,90)  # below throughput SLO
        result=self.rightsize()
        self.assertEqual(result['recommendation'],2)
        self.assertTrue(result['checkpoint_required'])
        self.assertEqual(result['candidates'][0]['trials'],3)
        self.assertEqual(self.rightsize(now=8*86400)['reason'],'baseline_unverified')

    def test_benchmark_slo_memory_failure_and_efficiency(self):
        self.bench(4,400)
        self.bench(1,100)  # exactly same GPU time, no improvement
        self.bench(2,300,peak_memory=70000)
        self.bench(3,390,latency=30)
        self.assertIsNone(self.rightsize()['recommendation'])

    def test_failed_benchmark_blocks_candidate(self):
        self.bench(4,200)
        self.bench(2,150)
        self.e.benchmark('alice','train',count=2,observed=130,now=130,throughput=0,
                         latency=0,peak_memory=0,device_memory=80000,duration=120,success=False)
        self.assertIsNone(self.rightsize()['recommendation'])

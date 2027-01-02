import tempfile
import unittest
from pathlib import Path

from bursting import Bursting
from capacity import Capacity
from spot_intelligence import Intelligence
from standby import Standby
from workload_binding import WorkloadBinding


class IntelligenceTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store);self.f=self.b.federation
        self.i=Intelligence(self.store)
        self.b.offer('spot','aws','eu','nvidia.com/gpu','H100',80000,1,20,20,True,['train'])
        self.b.offer('regular','gcp','eu','nvidia.com/gpu','H100',80000,2,20,20,False,['train'])
        self.b.offer('regular2','azure','eu','nvidia.com/gpu','H100',80000,3,20,20,False,['train'])
        for t in ('alice','bob','carol','dave','eve','frank','quote'):
            self.f.policy(t,2,['eu'])

    def request(self,**changes):
        req=dict(resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                 start=150,end=500,max_charge=10000,regions=[],datasets=['train'],
                 exclude_clusters=[],allow_spot=True)
        req.update(changes);return req

    def launch(self,t,state='ready'):
        self.b.create(t,'a',now=100,**self.request())
        if state=='ready':
            self.b.ready(t,'a',instance=t+'-instance',cluster=t+'-cluster',pool='pool',
                         observed=120,now=120,node=t+'-node',node_uid=t+'-uid',provider_id='aws:///'+t)
        elif state=='unusable':
            self.b.allocated_unready(t,'a',instance=t+'-instance',now=120)
        elif state=='failed':
            self.b.failed(t,'a',confirmed_no_allocation=True,now=120)

    def cohort(self):
        for t in ('alice','bob','carol'):
            self.launch(t)
        self.launch('dave','unusable')
        self.launch('eve','failed')
        self.launch('frank','pending')
        self.b.interrupt('bob','a',incident='notice',observed=139,now=140)
        self.b.interrupt('bob','a',incident='notice',observed=139,now=141)
        self.b.drain('carol','a',now=145)
        self.f.observe('alice-cluster','pool','eu','aws','nvidia.com/gpu','H100',2,80000,1,150,True,['train'],150)

    def history(self,**changes):
        args=dict(now=150,lookback=100,min_launches=3,min_exposures=3,max_age=30)
        args.update(changes)
        return self.i.history('spot',**args)

    def test_native_cohort_exposure_and_idempotent_notice(self):
        self.cohort()
        r=self.history()
        self.assertTrue(r['ready'])
        self.assertEqual(r['resolved_launches'],4)
        self.assertEqual(r['unusable_launches'],1)
        self.assertEqual(r['closed_without_allocation'],1)
        self.assertEqual(r['unresolved_launches'],1)
        self.assertEqual(r['exposed_allocations'],3)
        self.assertEqual(r['notice_allocations'],1)
        self.assertEqual(r['exposed_gpu_seconds'],150)
        self.assertEqual(r['risk_bps'],3334)
        with self.store.tx() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM burst_lifecycle WHERE event='notice'").fetchone()[0],1)

    def test_unknown_or_stale_evidence_never_invents_risk(self):
        self.launch('alice')
        self.assertFalse(self.history()['ready'])
        self.assertIsNone(self.history()['risk_bps'])
        self.launch('bob');self.launch('carol')
        self.b.drain('bob','a',now=145);self.b.drain('carol','a',now=145)
        self.assertEqual(self.history(now=200)['reason'],'stale_lifecycle_evidence')

    def test_opt_in_standby_signal_and_timestamp_replay(self):
        self.cohort()
        binding=WorkloadBinding(self.store)
        binding.namespace('alice','alice-cluster','alice')
        req=self.request();req.pop('allow_spot')
        self.f.reserve('alice','source',now=150,**req)
        standby=Standby(self.store)
        standby.limit('alice',extra_gpus=2,max_charge=10000)
        standby.arm('alice','source','a',providers=['gcp'],offer_ids=['regular'],
                    max_charge=10000,risk_bps=3000,max_age=30,max_lead=100,now=150)
        self.assertEqual(self.i.tick(now=150),[])
        self.i.enable('alice','source',lookback=100,min_launches=3,min_exposures=3,max_age=30)
        self.assertTrue(self.i.tick(now=150)[0]['published'])
        self.assertFalse(self.i.tick(now=151)[0]['published'])
        self.assertEqual(standby.tick(now=151)[0]['state'],'pending')
        self.assertFalse(self.i.tick(now=181)[0]['published'])

    def test_quote_ranking_freshness_capacity_and_budget(self):
        for at in (130,140,150):
            for offer,rate,count in [('spot',8,2),('regular',2,4),('regular2',1,1)]:
                self.i.quote(offer,observed=at,rate=rate,available=count,reference='quote-'+str(at),now=at)
        r=self.i.recommend('quote',now=150,quote_max_age=60,**self.request(start=200,max_charge=4000))
        self.assertTrue(r['advisory_only'])
        self.assertEqual([x['offer'] for x in r['ranked_offers']],['regular'])
        reasons={x['offer']:x['reason'] for x in r['unverified_offers']}
        self.assertEqual(reasons,{'spot':'observed_price_above_budget','regular2':'observed_capacity_below_gang'})
        r=self.i.recommend('quote',now=180,quote_max_age=20,**self.request(start=250))
        self.assertFalse(r['ranked_offers'])
        self.assertEqual(len(r['unverified_offers']),3)

    def test_quote_idempotency_and_scope(self):
        args=dict(observed=100,rate=2,available=2,reference='q',now=100)
        self.i.quote('spot',**args);self.i.quote('spot',**args)
        with self.assertRaises(ValueError):
            self.i.quote('spot',**dict(args,rate=9))
        with self.assertRaises(ValueError):
            self.i.quote('spot',**dict(args,observed=101,now=101,available=21))
        with self.store.tx() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM offer_quote').fetchone()[0],1)

    def test_adverse_trend_and_out_of_horizon_fail_closed(self):
        for at,rate,available in [(130,1,8),(140,2,6),(150,3,4)]:
            self.i.quote('regular',observed=at,rate=rate,available=available,reference='q'+str(at),now=at)
        r=self.i.recommend('quote',now=150,quote_max_age=60,**self.request(start=200,allow_spot=False))
        summary=r['unverified_offers'][0]['quote']
        self.assertEqual(summary['forecast_available'],0)
        self.assertEqual(summary['forecast_upper_rate'],5)
        self.assertEqual(r['unverified_offers'][0]['reason'],'observed_capacity_below_gang')
        r=self.i.recommend('quote',now=160,quote_max_age=60,**self.request(start=220,allow_spot=False))
        self.assertEqual(r['unverified_offers'][0]['quote']['reason'],'forecast_horizon_exceeds_sample_span')

    def test_expired_allocation_is_not_unusable_provider_outcome(self):
        self.cohort()
        self.b.create('quote','short',now=100,**self.request(start=130,end=140))
        self.b.ready('quote','short',instance='late',cluster='late',pool='late',observed=150,now=150)
        r=self.history()
        self.assertEqual(r['not_admitted_launches'],1)
        self.assertEqual(r['unusable_launches'],1)
        self.assertEqual(r['risk_bps'],3334)

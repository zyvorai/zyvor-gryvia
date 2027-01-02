import tempfile
import unittest
from pathlib import Path
from decimal import Decimal

from bursting import Bursting
from capacity import Capacity
from cloud_quotes import CloudQuotes
from cloud_supply import Supply, aws_signals, azure_signals, gcp_signals

NOW=1700000100


class FakeRest:
    def __init__(self, responses): self.responses=iter(responses);self.paths=[]
    def request(self, method,path):
        self.paths.append((method,path));return 200,next(self.responses)


class AWS:
    def get_caller_identity(self): return {'Account':'123456789012'}
    def describe_instance_type_offerings(self,**kw):
        return {'InstanceTypeOfferings':[{'Location':'us-east-1a','InstanceType':'p5.48xlarge'}]}
    def get_service_quota(self,**kw):
        return {'Quota':{'ServiceCode':'ec2','QuotaCode':kw['QuotaCode'],'GlobalQuota':False,'Value':96.0,
            'UsageMetric':{'MetricNamespace':'AWS/Usage','MetricName':'ResourceCount','MetricDimensions':{'Service':'EC2'}}}}
    def get_metric_statistics(self,**kw):
        from datetime import datetime,timezone
        return {'Datapoints':[{'Timestamp':datetime.fromtimestamp(NOW-NOW%60-60,timezone.utc),'Maximum':48.0}]}


class CollectorsTest(unittest.TestCase):
    def test_aws_market_and_quota_separate(self):
        a=AWS();clients={k:a for k in ('sts','ec2','service-quotas','cloudwatch')}
        spec=dict(account='123456789012',cloud_region='us-east-1',zone='us-east-1a',instance='p5.48xlarge',
                  quotas=[dict(scope='region',metric='L-TEST',per_instance=48)])
        result=aws_signals(spec,NOW,clients)
        self.assertTrue(result['marketed'])
        self.assertEqual(result['quotas'][0]['used'],48)
        self.assertNotIn('available',result)
        a.get_metric_statistics=lambda **kw:{'Datapoints':[]}
        self.assertIsNone(aws_signals(spec,NOW,clients)['quotas'][0]['used'])
        with self.assertRaises(ValueError): aws_signals(dict(spec,account='000000000000'),NOW,clients)

    def test_azure_paging_missing_and_redirect_rejected(self):
        spec=dict(account='12345678-1234-1234-1234-123456789012',cloud_region='eastus',
                  quotas=[dict(scope='region',metric='cores',per_instance=8),
                          dict(scope='region',metric='ncfamily',per_instance=8)])
        base=f"https://management.azure.com/subscriptions/{spec['account']}/providers/Microsoft.Compute/locations/eastus/usages"
        r=dict(name={'value':'cores'},limit=100,currentValue=20)
        rest=FakeRest([dict(value=[r],nextLink=base+'?page=2'),dict(value=[])])
        output=azure_signals(spec,NOW,rest)
        self.assertIsNone(output['marketed'])
        self.assertIsNone(output['quotas'][1]['used'])
        with self.assertRaises(ValueError):
            azure_signals(spec,NOW,FakeRest([dict(value=[r],nextLink='https://evil.invalid/')]))
        with self.assertRaises(ValueError):
            azure_signals(spec,NOW,FakeRest([dict(value=[r,r])]))

    def test_gcp_regional_global(self):
        spec=dict(account='project-a',cloud_region='us-central1',quotas=[
            dict(scope='region',metric='NVIDIA_H100_GPUS',per_instance=8),
            dict(scope='global',metric='GPUS_ALL_REGIONS',per_instance=8)])
        project=dict(name='project-a',quotas=[dict(metric='GPUS_ALL_REGIONS',limit=32,usage=16)])
        region=dict(name='us-central1',quotas=[dict(metric='NVIDIA_H100_GPUS',limit=64,usage=8)])
        rest=FakeRest([project,region]);result=gcp_signals(spec,NOW,rest)
        self.assertEqual([r['used'] for r in result['quotas']],[16,8])
        self.assertEqual(rest.paths[1][1],'/compute/v1/projects/project-a/regions/us-central1')
        with self.assertRaises(ValueError):
            gcp_signals(spec,NOW,FakeRest([dict(project,name='wrong'),region]))


class SupplyTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store);self.b.federation.policy('alice',32,['eu','us'])
        self.b.offer('primary','aws','eu','nvidia.com/gpu','H100',80000,100,32,10,True,[])
        self.b.offer('alternate','azure','us','nvidia.com/gpu','H100',80000,100,32,10,False,[])
        self.b.offer('local-alt','azure','eu','nvidia.com/gpu','H100',80000,100,32,10,False,[])
        self.prices=CloudQuotes(self.store,{p:lambda s,t:(t-1,Decimal('3.6')) for p in ('aws','azure')})
        def mapping(provider,region,spot):
            return dict(provider=provider,region=region,sku='H100',memory=80000,spot=spot,gpu_count=4,
                        currency='USD',cloud_region=region+'-1',zone=region+'-1a',instance='machine')
        self.prices.pin('primary',spec=mapping('aws','eu',True))
        for offer,region in [('alternate','us'),('local-alt','eu')]:
            self.prices.pin(offer,spec=mapping('azure',region,False))
        self.used=4
        def collect(spec,now):
            return dict(marketed=None,quotas=[dict(scope='region',metric='cores',per_instance=4,limit=32,used=self.used)])
        self.s=Supply(self.store,{'azure':collect,'aws':collect})
        for offer,provider,region,spot in [('primary','aws','eu',True),('alternate','azure','us',False),('local-alt','azure','eu',False)]:
            spec=dict(provider=provider,spot=spot,gpu_count=4,cloud_region=region+'-1',zone=region+'-1a',instance='machine',
                   account='account',quotas=[dict(scope='region',metric='cores',per_instance=4)])
            self.s.pin(offer,spec=spec)
            self.prices.sample(offer,now=NOW)
        self.s.sample('alternate',now=NOW)

    def attest(self,offer='alternate',counts=(6,5,4)):
        for i,n in enumerate(counts):
            self.s.attest(offer,observed=NOW-60+30*i,instances=n,reference=f'evidence-{i}',now=NOW)

    def req(self,**changes):
        args=dict(resource='nvidia.com/gpu',sku='H100',count=8,memory=80000,start=NOW+30,end=NOW+100,
            max_charge=1000000,regions=[],datasets=[],exclude_clusters=[],allow_spot=True)
        args.update(changes);return args

    def test_supply_unknown_despite_quota(self):
        result=self.s.forecast('alternate',now=NOW)
        self.assertEqual(result['quota_instances'],7)
        self.assertIsNone(result['forecast_instances'])
        self.assertEqual(result['reason'],'insufficient_supply_evidence')

    def test_conservative_trend_and_quota_cap(self):
        self.attest()
        result=self.s.forecast('alternate',now=NOW,horizon=30)
        self.assertEqual(result['forecast_instances'],3)
        self.used=28
        self.s.sample('alternate',now=NOW+1)
        self.assertEqual(self.s.forecast('alternate',now=NOW+1,horizon=10)['forecast_instances'],1)
        self.assertEqual(self.s.forecast('alternate',now=NOW+400)['reason'],'quota_unknown_or_stale')

    def test_forecast_rejects_unobserved_horizon(self):
        self.attest()
        self.assertEqual(self.s.forecast('alternate',now=NOW,horizon=90)['reason'],'forecast_horizon_exceeds_evidence')

    def test_failover_separation_and_shortage(self):
        self.attest()
        result=self.s.failover('alice',primary='primary',now=NOW,**self.req())
        self.assertEqual([r['offer'] for r in result['ranked']],['alternate'])
        self.assertEqual(result['ranked'][0]['instances'],2)
        self.assertEqual(result['ranked'][0]['spare_instances'],1)
        self.assertTrue(result['advisory_only'])
        result=self.s.failover('alice',primary='primary',now=NOW,**self.req(count=16))
        self.assertFalse(result['ranked'])
        self.assertIn('projected_shortage',[r['reason'] for r in result['rejected']])
        with self.store.tx() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM burst_intent').fetchone()[0],0)

    def test_attestation_replay_and_retirement(self):
        self.attest()
        self.s.attest('alternate',observed=NOW,instances=4,reference='evidence-2',now=NOW)
        with self.assertRaises(ValueError):
            self.s.attest('alternate',observed=NOW,instances=3,reference='evidence-2',now=NOW)
        with self.assertRaises(ValueError):
            self.s.attest('alternate',observed=NOW+1,instances=9,reference='wrong',now=NOW+1)
        self.b.retire('alternate')
        with self.assertRaises(ValueError): self.s.sample('alternate',now=NOW+1)

    def test_refresh_isolates_errors_and_pages(self):
        def error(*args): raise RuntimeError('unreachable')
        self.s.collectors['azure']=error
        page=self.s.refresh(limit=2,now=NOW+1)
        self.assertEqual(page['next_after'],'local-alt')
        self.assertTrue(all(r['error']=='collection_rejected' for r in page['results']))
        page=self.s.refresh(limit=2,after=page['next_after'],now=NOW+1)
        self.assertIsNone(page['next_after'])
        self.assertEqual(page['results'][0]['offer'],'primary')

    def test_unknown_usage_never_synthesizes_capacity(self):
        self.attest();self.used=None
        self.s.sample('alternate',now=NOW+1)
        self.assertEqual(self.s.forecast('alternate',now=NOW+1)['reason'],'quota_unknown_or_stale')


if __name__=='__main__': unittest.main()

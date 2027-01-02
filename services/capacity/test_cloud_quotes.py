import tempfile
import unittest
from pathlib import Path
from decimal import Decimal
from datetime import datetime, timezone

from capacity import Capacity
from bursting import Bursting
from cloud_quotes import CloudQuotes, aws_price, azure_price, gcp_price, micros


NOW=1700000000
DATE=datetime.fromtimestamp(NOW-10,timezone.utc).isoformat()


class FakeEC2:
    def describe_instance_types(self, **kw):
        return {'InstanceTypes':[{'InstanceType':'p5.48xlarge','GpuInfo':{'Gpus':[
            {'Count':8,'Name':'H100','Manufacturer':'NVIDIA','MemoryInfo':{'SizeInMiB':81920}}]}}]}

    def describe_spot_price_history(self, **kw):
        return {'SpotPriceHistory':[dict(InstanceType='p5.48xlarge',AvailabilityZone='us-east-1a',
            ProductDescription='Linux/UNIX',Timestamp=DATE,SpotPrice='14.4')]}


class CollectorsTest(unittest.TestCase):
    def test_aws_shape_and_price(self):
        spec=dict(spot=True,cloud_region='us-east-1',zone='us-east-1a',instance='p5.48xlarge',
            gpu_count=8,gpu_model='H100',manufacturer='NVIDIA',memory=80000)
        self.assertEqual(aws_price(spec,NOW,FakeEC2()),(NOW-10,Decimal('14.4')))
        self.assertEqual(micros(Decimal('14.4'),8),500)
        with self.assertRaises(ValueError): aws_price(dict(spec,gpu_count=4),NOW,FakeEC2())
        with self.assertRaises(ValueError): aws_price(dict(spec,spot=False),NOW,FakeEC2())
        with self.assertRaises(ValueError): aws_price(spec,NOW+86401,FakeEC2())

    def test_azure_exact_meter_filter_and_paging(self):
        spec=dict(cloud_region='eastus',instance='Standard_NC4as_T4_v3',meter='meter-a',
                  sku_name='NC4as T4 v3 Spot',product_name='GPU Linux',spot=True)
        row=dict(meterId='meter-a',armRegionName='eastus',armSkuName=spec['instance'],
                 currencyCode='USD',type='Consumption',unitOfMeasure='1 Hour',skuName=spec['sku_name'],
                 productName=spec['product_name'],tierMinimumUnits=0,effectiveStartDate=DATE,retailPrice=Decimal('0.36'))
        calls=[]
        def fetch(url):
            calls.append(url)
            return {'Items':[dict(row,meterId='wrong') if len(calls)==1 else row],
                'NextPageLink':'https://prices.azure.com/api/retail/prices?page=2' if len(calls)==1 else None}
        self.assertEqual(azure_price(spec,NOW,fetch),(NOW-10,Decimal('.36')))
        self.assertEqual(len(calls),2)
        with self.assertRaises(ValueError):
            azure_price(spec,NOW,lambda u:{'Items':[row],'NextPageLink':'https://evil.invalid/api/retail/prices'})
        with self.assertRaises(ValueError):
            azure_price(spec,NOW,lambda u:{'Items':[row,dict(row,retailPrice='0.4')]})
        with self.assertRaises(ValueError):
            azure_price(spec,NOW,lambda u:{'Items':[dict(row,tierMinimumUnits=1)]})

    def test_gcp_component_pricing_no_gpu_only_inference(self):
        spec=dict(cloud_region='us-central1',spot=False,service='service',components=[
            dict(sku='gpu',quantity='2',unit='h'),dict(sku='ram',quantity='16',unit='GiBy.h')])
        def sku(id,unit,nanos):
            return dict(skuId=id,serviceRegions=['us-central1'],category={'usageType':'OnDemand'},
                pricingInfo=[dict(effectiveTime=DATE,pricingExpression=dict(usageUnit=unit,tieredRates=[
                    dict(startUsageAmount=0,unitPrice=dict(currencyCode='USD',nanos=nanos))]))])
        rows=[sku('gpu','h',500000000),sku('ram','GiBy.h',10000000)]
        def fetch(url,headers):
            self.assertEqual(headers['Authorization'],'Bearer token')
            return {'skus':rows}
        self.assertEqual(gcp_price(spec,NOW,fetch,'token'),(NOW-10,Decimal('1.16')))
        with self.assertRaises(ValueError): gcp_price(spec,NOW,lambda *_:{'skus':rows[:1]},'token')
        with self.assertRaises(ValueError): gcp_price(dict(spec,spot=True),NOW,fetch,'token')
        rows[0]['pricingInfo'][0]['pricingExpression']['tieredRates'].append({'startUsageAmount':1})
        with self.assertRaises(ValueError): gcp_price(spec,NOW,fetch,'token')

    def test_rounding_and_malformed(self):
        self.assertEqual(micros('0.000001',8),1)
        for x in ('NaN','Infinity','-1','1e999999',True,0.3):
            with self.subTest(x=x), self.assertRaises(ValueError): micros(x)


class LedgerTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store)
        self.b.federation.policy('alice',20,['eu'])
        self.b.offer('spot','aws','eu','nvidia.com/gpu','H100',80000,100,20,20,True,[])
        self.b.offer('single','gcp','eu','nvidia.com/gpu','H100',80000,100,20,20,False,[])
        self.q=CloudQuotes(self.store,{'aws':lambda spec,now:(now-5,Decimal('3.6')),
                                      'gcp':lambda spec,now:(now-5,Decimal('0.36'))})
        self.spec=dict(provider='aws',region='eu',sku='H100',memory=80000,spot=True,
                       gpu_count=8,currency='USD',cloud_region='eu-west-1')
        self.q.pin('spot',spec=self.spec)
        self.q.pin('single',spec=dict(self.spec,provider='gcp',spot=False,gpu_count=1))

    def request(self,**changes):
        req=dict(resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                 start=NOW+30,end=NOW+100,max_charge=1000000,regions=[],datasets=[],
                 exclude_clusters=[],allow_spot=True)
        req.update(changes);return req

    def test_price_only_catalog_and_whole_vm_rank(self):
        self.q.sample('spot',now=NOW)
        self.q.sample('single',now=NOW)
        catalog={x['offer']:x for x in self.q.catalog(now=NOW)}
        self.assertEqual(catalog['spot']['price']['rate'],125)
        self.assertEqual(catalog['spot']['approved_rate'],100)
        self.assertIsNone(catalog['spot']['availability'])
        rank=self.q.rank('alice',now=NOW,**self.request())
        self.assertEqual([x['offer'] for x in rank['ranked']],['single','spot'])
        self.assertEqual(rank['ranked'][1]['billed_gpus'],8)
        self.assertEqual(rank['ranked'][1]['provider_charge'],100000)
        self.assertTrue(rank['advisory_only'])
        with self.store.tx() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM burst_intent').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM offer_quote').fetchone()[0],0)

    def test_stale_quote_and_budget_filters(self):
        self.q.sample('spot',now=NOW-301)
        self.q.sample('single',now=NOW)
        rank=self.q.rank('alice',now=NOW,**self.request(max_charge=20000))
        self.assertEqual([x['offer'] for x in rank['ranked']],['single'])
        self.assertEqual(rank['unverified'][0]['reason'],'no_fresh_provider_price')
        self.q.sample('spot',now=NOW)
        rank=self.q.rank('alice',now=NOW,**self.request(max_charge=20000))
        self.assertEqual(rank['unverified'][0]['reason'],'provider_estimate_exceeds_budget')

    def test_attested_join_is_conservative_and_idempotent(self):
        self.q.sample('single',now=NOW)
        self.q.sample('spot',now=NOW)
        args=dict(available=2,capacity_observed=NOW-2,capacity_reference='operator-1',now=NOW)
        self.assertTrue(self.q.publish('single',**args)['published'])
        self.assertFalse(self.q.publish('single',**args)['published'])
        with self.assertRaises(ValueError): self.q.publish('spot',**args)
        with self.assertRaises(ValueError): self.q.publish('single',**dict(args,available=21))
        with self.assertRaises(ValueError): self.q.publish('single',**dict(args,now=NOW+301))
        with self.store.tx() as c:
            self.assertEqual(tuple(c.execute('SELECT observed,rate,available FROM offer_quote').fetchone()),(NOW-2,100,2))

    def test_bounded_refresh_and_failure_isolation(self):
        def fail(*args):
            raise RuntimeError('provider not reachable')
        self.q.collectors['gcp']=fail
        first=self.q.refresh(limit=1,now=NOW)
        self.assertEqual(first['next_after'],'single')
        self.assertEqual(first['results'][0]['error'],'collection_rejected')
        second=self.q.refresh(limit=1,after=first['next_after'],now=NOW)
        self.assertIsNone(second['next_after'])
        self.assertEqual(second['results'][0]['price']['rate'],125)

    def test_pin_replay_retirement(self):
        self.q.pin('spot',spec=self.spec)
        with self.assertRaises(ValueError): self.q.pin('spot',spec=dict(self.spec,gpu_count=4))
        self.q.sample('spot',now=NOW)
        self.q.sample('spot',now=NOW)
        with self.assertRaises(ValueError): self.q.sample('spot',now=NOW-1)
        self.b.retire('spot')
        with self.assertRaises(ValueError): self.q.sample('spot',now=NOW+1)
        self.assertEqual([x['offer'] for x in self.q.catalog(now=NOW)],['single'])


if __name__=='__main__':
    unittest.main()

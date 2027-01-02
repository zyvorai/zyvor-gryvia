import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

from aws_adapter import EC2Adapter, token
from burst_worker import AdapterError
from bursting import Bursting
from capacity import Capacity
from federated import FederatedCapacity

ACCOUNT='123456789012'
REGION='eu-west-1'
INSTANCE='i-1234567890abcdef0'
IMAGE='ami-12345678'
SUBNET='subnet-12345678'


class EC2:
    def __init__(self):
        self.meta=SimpleNamespace(region_name=REGION)
        self.instance=None
        self.launches=[]
        self.terminations=[]
        self.unknown=False
        self.gpu_count=2
        self.healthy=True

    def describe_instance_types(self,**kwargs):
        return {'InstanceTypes':[{'InstanceType':'p5.test','GpuInfo':{'Gpus':[
            {'Manufacturer':'NVIDIA','Name':'H100','Count':self.gpu_count,'MemoryInfo':{'SizeInMiB':81920}}]}}]}

    def describe_instances(self,**kwargs):
        return {'Reservations':[{'OwnerId':ACCOUNT,'Instances':[copy.deepcopy(self.instance)]}]} if self.instance else {'Reservations':[]}

    def run_instances(self,**spec):
        self.launches.append(spec)
        self.instance=dict(InstanceId=INSTANCE,ImageId=IMAGE,InstanceType='p5.test',SubnetId=SUBNET,
                           ClientToken=spec['ClientToken'],Tags=spec['TagSpecifications'][0]['Tags'],
                           State={'Name':'running'})
        if 'InstanceMarketOptions' in spec:
            self.instance['InstanceLifecycle']='spot'
        if self.unknown:
            raise RuntimeError('unknown response')
        return {'Instances':[self.instance]}

    def describe_instance_status(self,**kwargs):
        return {'InstanceStatuses':[{'InstanceId':INSTANCE,'InstanceStatus':{'Status':'ok' if self.healthy else 'initializing'},
                    'SystemStatus':{'Status':'ok'}}]}

    def terminate_instances(self,**kwargs):
        self.terminations.append(kwargs)
        self.instance['State']['Name']='shutting-down'


class Probe:
    def __init__(self):
        self.ready=True
        self.drained=False
        self.overrides={}

    def reconcile(self,cmd):
        base=dict(command_id=cmd['command_id'],instance=cmd['instance'])
        if cmd['probe_action']=='drain':
            return dict(base,status='drained' if self.drained else 'pending',confirmed_no_workloads=self.drained)
        if not self.ready:
            return dict(base,status='pending')
        result=dict(base,status='ready',cluster=cmd['expected_cluster'],pool=cmd['expected_pool'],
                    observed=100,exclusive=True,datasets=cmd['offer_datasets'],
                    **{k:cmd[k] for k in ('provider','region','resource','sku','count','memory')})
        result.update(self.overrides)
        return result


class AWSAdapterTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.f=FederatedCapacity(self.store)
        self.f.policy('alice',4,['eu'])
        self.b=Bursting(self.store)
        self.b.offer('regular','aws','eu','nvidia.com/gpu','H100',80000,10,4,10,False,['train'])
        self.b.create('alice','a',now=100,resource='nvidia.com/gpu',sku='H100',count=2,memory=80000,
                      start=120,end=160,max_charge=10000,regions=[],datasets=['train'],exclude_clusters=[],allow_spot=False)
        self.config=dict(account=ACCOUNT,aws_region=REGION,region='eu',cluster='aws-cluster',offers={
            'regular':dict(image=IMAGE,subnet=SUBNET,security_groups=['sg-12345678'],instance_type='p5.test',
                           sku='H100',gpu_name='H100',count=2,memory=80000,max_rate=10,spot=False)})
        self.ec2=EC2()
        self.probe=Probe()
        self.now=100
        self.a=EC2Adapter(self.store,self.ec2,ACCOUNT,self.config,self.probe,clock=lambda:self.now)
        self.cmd=self.b.commands(now=100)[0]

    def test_native_launch_and_verification(self):
        self.assertEqual(self.a.reconcile(self.cmd)['status'],'pending')
        spec=self.ec2.launches[0]
        self.assertEqual(spec['ClientToken'],token('alice','a'))
        self.assertEqual(spec['MinCount'],1)
        self.assertFalse(spec['NetworkInterfaces'][0]['AssociatePublicIpAddress'])
        self.assertEqual(spec['MetadataOptions']['HttpTokens'],'required')
        self.probe.ready=False
        self.assertEqual(self.a.reconcile(self.cmd)['status'],'pending')
        self.probe.ready=True
        result=self.a.reconcile(self.cmd)
        self.assertEqual(result['status'],'ready')
        self.assertEqual(result['instance'],'aws-'+ACCOUNT+'-'+REGION+'-'+INSTANCE)
        self.assertEqual(len(self.ec2.launches),1)

    def test_ambiguous_launch_recovered_by_token(self):
        self.ec2.unknown=True
        with self.assertRaises(RuntimeError):
            self.a.reconcile(self.cmd)
        restart=EC2Adapter(Capacity(self.store.path),self.ec2,ACCOUNT,self.config,self.probe,clock=lambda:self.now)
        self.assertEqual(restart.reconcile(self.cmd)['status'],'ready')
        self.assertEqual(len(self.ec2.launches),1)

    def test_unknown_absent_never_recreated(self):
        self.a.reconcile(self.cmd)
        self.ec2.instance=None
        self.now=150
        cmd=dict(self.cmd,allow_create=False)
        self.assertEqual(self.a.reconcile(cmd)['status'],'pending')
        self.assertEqual(len(self.ec2.launches),1)

    def test_expired_untouched_command_closed(self):
        self.now=150
        result=self.a.reconcile(dict(self.cmd,allow_create=False))
        self.assertTrue(result['confirmed_no_allocation'])
        self.now=100
        self.assertEqual(self.a.reconcile(self.cmd)['status'],'absent')
        self.assertFalse(self.ec2.launches)

    def test_wrong_shape_and_changed_config(self):
        self.ec2.gpu_count=1
        with self.assertRaises(AdapterError):
            self.a.reconcile(self.cmd)
        self.assertFalse(self.ec2.launches)
        self.ec2.gpu_count=2
        self.a.reconcile(self.cmd)
        other=copy.deepcopy(self.config)
        other['offers']['regular']['subnet']='subnet-87654321'
        changed=EC2Adapter(self.store,self.ec2,ACCOUNT,other,self.probe,clock=lambda:self.now)
        with self.assertRaises(AdapterError):
            changed.reconcile(self.cmd)

    def test_health_and_attestation_gate(self):
        self.a.reconcile(self.cmd)
        self.ec2.healthy=False
        self.assertEqual(self.a.reconcile(self.cmd)['status'],'pending')
        self.ec2.healthy=True
        self.probe.overrides={'count':1}
        with self.assertRaises(AdapterError):
            self.a.reconcile(self.cmd)

    def test_lifecycle_drain_then_termination(self):
        self.a.reconcile(self.cmd)
        ready=self.a.reconcile(self.cmd)
        self.b.ready('alice','a',instance=ready['instance'],cluster=ready['cluster'],pool=ready['pool'],observed=100,now=100)
        self.b.drain('alice','a',now=101)
        cmd=self.b.commands(now=101)[0]
        self.assertEqual(self.a.reconcile(cmd)['status'],'pending')
        self.probe.drained=True
        self.assertTrue(self.a.reconcile(cmd)['confirmed_no_workloads'])
        self.b.drained('alice','a',confirmed_no_workloads=True,now=101)
        cmd=self.b.commands(now=101)[0]
        self.assertEqual(self.a.reconcile(cmd)['status'],'pending')
        self.assertEqual(self.ec2.terminations,[{'InstanceIds':[INSTANCE]}])
        self.assertEqual(self.a.reconcile(cmd)['status'],'pending')
        self.ec2.instance['State']['Name']='terminated'
        self.assertTrue(self.a.reconcile(cmd)['confirmed_absent'])

    def test_foreign_instance_never_terminated(self):
        self.a.reconcile(self.cmd)
        self.ec2.instance['Tags'][0]['Value']='foreign'
        with self.assertRaises(AdapterError):
            self.a.reconcile(self.cmd)
        self.assertFalse(self.ec2.terminations)

    def test_concurrent_launch_claim(self):
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(lambda _:self.a.reconcile(self.cmd),range(4)))
        self.assertEqual(len(self.ec2.launches),1)

    def test_spot_launch_options(self):
        offer=copy.deepcopy(self.config['offers']['regular'])
        offer['spot']=True
        offer['spot_max_price']='10.0'
        self.config['offers']['regular']=offer
        adapter=EC2Adapter(self.store,self.ec2,ACCOUNT,self.config,self.probe,clock=lambda:self.now)
        adapter.reconcile(dict(self.cmd,spot=1))
        spot=self.ec2.launches[0]['InstanceMarketOptions']['SpotOptions']
        self.assertEqual(spot['SpotInstanceType'],'one-time')
        self.assertEqual(spot['MaxPrice'],'10.0')

    def test_inventory_scan_and_explicit_loss(self):
        self.a.reconcile(self.cmd)
        ready=self.a.reconcile(self.cmd)
        self.b.ready('alice','a',instance=ready['instance'],cluster=ready['cluster'],pool=ready['pool'],observed=100,now=100)
        self.now=110
        self.probe.overrides={'observed':110}
        self.assertEqual(self.a.scan(self.b)['refreshed'],1)
        self.ec2.instance['State']['Name']='stopped'
        self.assertEqual(self.a.scan(self.b)['draining'],1)
        self.assertEqual(self.b.get('alice','a')['state'],'draining')

    def test_spot_event_scoped_and_idempotent(self):
        from datetime import datetime,timezone
        offer=copy.deepcopy(self.config['offers']['regular'])
        offer['spot']=True
        offer['spot_max_price']='10.0'
        self.config['offers']['regular']=offer
        # Fixture's immutable catalog is adjusted before launch for this
        # isolated simulated spot scenario.
        with self.store.tx() as c:
            c.execute("UPDATE burst_offer SET spot=1 WHERE id='regular'")
        adapter=EC2Adapter(self.store,self.ec2,ACCOUNT,self.config,self.probe,clock=lambda:self.now)
        cmd=self.b.commands(now=100)[0]
        adapter.reconcile(cmd)
        ready=adapter.reconcile(cmd)
        self.b.ready('alice','a',instance=ready['instance'],cluster=ready['cluster'],pool=ready['pool'],observed=100,now=100)
        event={'source':'aws.ec2','detail-type':'EC2 Spot Instance Interruption Warning',
               'account':ACCOUNT,'region':REGION,'time':datetime.fromtimestamp(100,timezone.utc).isoformat(),
               'detail':{'instance-id':INSTANCE,'instance-action':'terminate'}}
        with self.assertRaises(AdapterError):
            adapter.spot_event(self.b,dict(event,account='000000000000'))
        first=adapter.spot_event(self.b,event)
        self.assertTrue(first['draining'])
        self.assertEqual(adapter.spot_event(self.b,event),first)
        with self.store.tx() as c:
            self.assertEqual(c.execute('SELECT incident FROM federation_quarantine WHERE cleared IS NULL').fetchone()[0],first['incident'])


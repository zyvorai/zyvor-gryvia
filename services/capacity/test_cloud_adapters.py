import copy
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from cloud_adapters import Azure, GCP, CloudAdapter, select_route, cid
from burst_worker import AdapterError
from capacity import Capacity

SUB='12345678-1234-1234-1234-123456789012'
NIC='/subscriptions/'+SUB+'/resourceGroups/rg/providers/Microsoft.Network/networkInterfaces/nic'
IMAGE='/subscriptions/'+SUB+'/resourceGroups/rg/providers/Microsoft.Compute/images/gpu'
UID='11111111-1111-1111-1111-111111111111'


class FakeRest:
    def __init__(self,provider):
        self.provider=provider
        self.obj=None
        self.calls=[]
        self.unknown=False
        self.public=False
        self.power='running'

    def request(self,method,path,body=None,headers=None,missing=False):
        self.calls.append((method,path,copy.deepcopy(body),headers))
        if method=='GET' and 'networkInterfaces/' in path:
            props={'ipConfigurations':[{'properties':{'publicIPAddress':{'id':'public'}} if self.public else {}}]}
            return 200,{'id':NIC,'location':'eastus','properties':props}
        if method=='GET' and '/acceleratorTypes/' in path:
            return 200,{'maximumCardsPerInstance':4}
        if method=='GET' and '/instanceView?' in path:
            return 200,{'statuses':[{'code':'PowerState/'+self.power}]}
        if method=='GET':
            return (200,copy.deepcopy(self.obj)) if self.obj else (404,None)
        if method in ('POST','PUT'):
            self.obj=copy.deepcopy(body)
            if self.provider=='azure':
                self.obj['id']=path.split('?')[0]
                self.obj['properties'].update(vmId=UID,provisioningState='Succeeded')
            else:
                self.obj.update(id='123456789',status='RUNNING',zone='zones/us-central1-a')
            if self.unknown:
                raise AdapterError('lost launch response')
            return 202,{}
        if method=='DELETE':
            self.obj=None
            return 202,{}
        raise AssertionError('unexpected request')


class Probe:
    def __init__(self):
        self.ready=True
        self.drained=False
        self.overrides={}

    def reconcile(self,cmd):
        base={'command_id':cmd['command_id'],'instance':cmd['instance']}
        if cmd['probe_action']=='drain':
            return dict(base,status='drained' if self.drained else 'pending',confirmed_no_workloads=self.drained)
        if not self.ready:
            return dict(base,status='pending')
        data=dict(base,status='ready',cluster=cmd['expected_cluster'],pool=cmd['expected_pool'],
                  observed=100,datasets=cmd['offer_datasets'],exclusive=True,
                  **{k:cmd[k] for k in ('provider','region','resource','sku','count','memory')})
        data.update(self.overrides)
        return data


class CloudTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.now=100
        self.probe=Probe()

    def adapter(self,provider,spot=False):
        base=dict(sku='T4',count=2,memory=16000,max_rate=10,spot=spot)
        self.rest=FakeRest(provider)
        if provider=='azure':
            offer=dict(base,nic_id=NIC,image_id=IMAGE,vm_size='Standard_NC-test',
                       admin_user='gryvia',ssh_public_key='ssh-ed25519 fake',spot_max_price=1.5)
            conf=dict(provider=provider,region='us',cluster='cluster',subscription=SUB,resource_group='rg',
                      location='eastus',offers={'offer':offer})
            native=Azure(conf,self.rest)
        else:
            offer=dict(base,machine_type='n1-standard-8',accelerator_type='nvidia-tesla-t4',
                       image='projects/images/global/images/gpu-image',
                       subnetwork='projects/p/regions/us-central1/subnetworks/private')
            conf=dict(provider=provider,region='us',cluster='cluster',project='p',zone='us-central1-a',offers={'offer':offer})
            native=GCP(conf,self.rest)
        self.conf=conf
        self.a=CloudAdapter(self.store,native,conf,self.probe,clock=lambda:self.now)
        cmd=dict(tenant='alice',id=provider+'-a',provider=provider,action='provision',region='us',
                 offer='offer',resource='nvidia.com/gpu',sku='T4',count=2,memory=16000,
                 rate=10,spot=int(spot),create_by=120,allow_create=True,offer_datasets=['train'])
        cmd['command_id']=cid(cmd,'provision')
        return cmd

    def action(self,cmd,name,identity):
        result=dict(cmd,action=name,instance=identity)
        result['command_id']=cid(result,name)
        return result

    def test_azure_conditional_launch(self):
        cmd=self.adapter('azure')
        self.assertEqual(self.a.reconcile(cmd)['status'],'pending')
        put=[c for c in self.rest.calls if c[0]=='PUT'][0]
        self.assertEqual(put[3],{'If-None-Match':'*'})
        self.assertTrue(put[2]['properties']['osProfile']['linuxConfiguration']['disablePasswordAuthentication'])
        self.probe.ready=False
        self.assertEqual(self.a.reconcile(cmd)['status'],'pending')
        self.probe.ready=True
        self.assertEqual(self.a.reconcile(cmd)['status'],'ready')
        self.assertEqual(sum(c[0]=='PUT' for c in self.rest.calls),1)

    def test_gcp_spot_create_shape_private_network(self):
        cmd=self.adapter('gcp',spot=True)
        self.a.reconcile(cmd)
        post=[c for c in self.rest.calls if c[0]=='POST'][0]
        self.assertIn('requestId=',post[1])
        self.assertEqual(post[2]['scheduling']['provisioningModel'],'SPOT')
        self.assertEqual(post[2]['guestAccelerators'][0]['acceleratorCount'],2)
        self.assertNotIn('accessConfigs',post[2]['networkInterfaces'][0])
        self.assertEqual(self.a.reconcile(cmd)['status'],'ready')

    def test_lost_response_and_no_duplicate(self):
        cmd=self.adapter('gcp')
        self.rest.unknown=True
        with self.assertRaises(AdapterError):
            self.a.reconcile(cmd)
        restarted=CloudAdapter(Capacity(self.store.path),self.a.provider,self.conf,self.probe,clock=lambda:self.now)
        self.assertEqual(restarted.reconcile(cmd)['status'],'ready')
        self.assertEqual(sum(c[0]=='POST' for c in self.rest.calls),1)

    def test_ambiguous_absence_never_confirms(self):
        cmd=self.adapter('azure')
        self.a.reconcile(cmd)
        self.rest.obj=None
        self.now=130
        self.assertEqual(self.a.reconcile(dict(cmd,allow_create=False))['status'],'pending')
        self.assertEqual(sum(c[0]=='PUT' for c in self.rest.calls),1)

    def test_expired_untouched_fenced(self):
        cmd=self.adapter('gcp')
        self.now=130
        self.assertTrue(self.a.reconcile(dict(cmd,allow_create=False))['confirmed_no_allocation'])
        self.now=100
        self.assertEqual(self.a.reconcile(cmd)['status'],'absent')
        self.assertFalse(any(c[0]=='POST' for c in self.rest.calls))

    def test_azure_public_nic_rejected(self):
        cmd=self.adapter('azure')
        self.rest.public=True
        with self.assertRaises(AdapterError):
            self.a.reconcile(cmd)
        self.assertFalse(any(c[0]=='PUT' for c in self.rest.calls))

    def test_drain_and_confirmed_delete_both_clouds(self):
        for name in ('azure','gcp'):
            cmd=self.adapter(name)
            self.now=100
            self.a.reconcile(cmd)
            ready=self.a.reconcile(cmd)
            identity=ready['instance']
            self.probe.drained=False
            drain=self.action(cmd,'checkpoint-and-drain',identity)
            self.assertEqual(self.a.reconcile(drain)['status'],'pending')
            self.probe.drained=True
            self.assertTrue(self.a.reconcile(drain)['confirmed_no_workloads'])
            delete=self.action(cmd,'terminate',identity)
            self.assertEqual(self.a.reconcile(delete)['status'],'pending')
            self.assertEqual(self.a.reconcile(delete)['status'],'pending')
            self.now=110
            self.assertTrue(self.a.reconcile(delete)['confirmed_absent'])

    def test_foreign_or_replaced_resource_no_delete(self):
        cmd=self.adapter('gcp')
        self.a.reconcile(cmd)
        ready=self.a.reconcile(cmd)
        self.rest.obj['id']='99999'
        with self.assertRaises(AdapterError):
            self.a.reconcile(self.action(cmd,'terminate',ready['instance']))
        self.assertFalse(any(c[0]=='DELETE' for c in self.rest.calls))

    def test_independent_inventory_mismatch(self):
        cmd=self.adapter('azure')
        self.a.reconcile(cmd)
        self.probe.overrides={'memory':1}
        with self.assertRaises(AdapterError):
            self.a.reconcile(cmd)

    def test_concurrent_create(self):
        cmd=self.adapter('azure')
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(lambda _:self.a.reconcile(cmd),range(4)))
        self.assertEqual(sum(c[0]=='PUT' for c in self.rest.calls),1)

    def test_route_scope(self):
        cmd=self.adapter('azure')
        self.assertIs(select_route([self.conf],cmd),self.conf)
        with self.assertRaises(AdapterError):
            select_route([self.conf,self.conf],cmd)
        with self.assertRaises(AdapterError):
            select_route([self.conf],dict(cmd,region='other'))

    def test_scope_changed_after_claim(self):
        cmd=self.adapter('gcp')
        self.a.reconcile(cmd)
        changed=copy.deepcopy(self.conf)
        changed['zone']='us-central1-b'
        other=CloudAdapter(self.store,GCP(changed,self.rest),changed,self.probe,clock=lambda:self.now)
        with self.assertRaises(AdapterError):
            other.reconcile(cmd)

    def test_ready_inventory_refresh_and_fence(self):
        from bursting import Bursting
        from federated import FederatedCapacity
        cmd=self.adapter('gcp')
        b=Bursting(self.store)
        FederatedCapacity(self.store).policy('alice',4,['us'])
        b.offer('offer','gcp','us','nvidia.com/gpu','T4',16000,10,4,10,False,['train'])
        b.create('alice',cmd['id'],now=100,resource='nvidia.com/gpu',sku='T4',count=2,
                 memory=16000,start=120,end=180,max_charge=10000,regions=[],datasets=['train'],
                 exclude_clusters=[],allow_spot=False)
        cmd=b.commands(now=100)[0]
        self.a.reconcile(cmd)
        receipt=self.a.reconcile(cmd)
        b.ready('alice',cmd['id'],instance=receipt['instance'],cluster=receipt['cluster'],
                pool=receipt['pool'],observed=100,now=100)
        self.now=110
        self.probe.overrides={'observed':110}
        self.assertEqual(self.a.scan(b)['refreshed'],1)
        self.rest.obj['status']='TERMINATED'
        self.assertEqual(self.a.scan(b)['draining'],1)
        self.assertEqual(b.get('alice',cmd['id'])['state'],'draining')

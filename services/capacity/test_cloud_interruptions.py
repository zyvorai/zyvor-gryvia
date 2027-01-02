import tempfile
import unittest
from pathlib import Path

from bursting import Bursting
from capacity import Capacity
from cloud_interruptions import Intake, collect
from workload_binding import WorkloadBinding
import test_cloud_adapters as fixtures
SUB, UID = fixtures.SUB, fixtures.UID


class Metadata:
    def __init__(self,values):
        self.values=values
    def read(self,key):
        return self.values[key]


class InterruptionTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.cap=Capacity(Path(tmp.name)/'capacity')
        self.b=Bursting(self.cap)
        self.b.federation.policy('alice',4,['us'])
        self.fixture=fixtures.CloudTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def allocation(self,provider):
        f=self.fixture
        cmd=f.adapter(provider,spot=True)
        self.b.offer('offer',provider,'us','nvidia.com/gpu','T4',16000,10,4,30,True,['train'])
        self.b.create('alice',cmd['id'],resource='nvidia.com/gpu',sku='T4',count=2,memory=16000,
                      start=200,end=400,max_charge=10000,regions=[],datasets=['train'],
                      exclude_clusters=[],allow_spot=True,now=100)
        f.a.reconcile(cmd)
        ready=f.a.reconcile(cmd)
        self.b.ready('alice',cmd['id'],instance=ready['instance'],cluster=ready['cluster'],
                     pool=ready['pool'],observed=100,now=100)
        self.intake=Intake(self.cap,f.store)
        self.receipt=dict(provider=provider,scope=f.a.provider.scope,name=f.a.provider.name(cmd['command_id']),
                          uid=UID if provider=='azure' else '123456789',event_id='event-1',
                          kind='Preempt' if provider=='azure' else 'preempted',observed=150)
        return cmd,ready

    def test_azure_filter_and_identity(self):
        values={'identity':{'vmId':UID,'subscriptionId':SUB,'resourceGroupName':'rg','location':'eastus','name':'vm'},
                'events':{'Events':[
                    dict(EventType='Preempt',EventStatus='Scheduled',EventId='id-1',ResourceType='VirtualMachine',Resources=['VM']),
                    dict(EventType='Reboot',EventStatus='Started',EventId='id-2',ResourceType='VirtualMachine',Resources=['other'])]}}
        receipt=collect('azure',Metadata(values),150)
        self.assertEqual(len(receipt),1)
        self.assertEqual(receipt[0]['uid'],UID)
        self.assertEqual(receipt[0]['scope'],SUB+'/rg/eastus')

    def test_gcp_preemption(self):
        meta=Metadata({'preempted':'TRUE','id':'12','name':'vm','project':'p','zone':'projects/3/zones/us-central1-a'})
        self.assertEqual(collect('gcp',meta,150)[0]['event_id'],'preempted-12')
        self.assertEqual(collect('gcp',Metadata({'preempted':'FALSE'}),150),[])
        with self.assertRaises(ValueError):
            collect('gcp',Metadata({'preempted':'unknown'}),150)

    def test_atomic_fence_and_recovery_worklist(self):
        cmd,ready=self.allocation('azure')
        req=dict(resource='nvidia.com/gpu',sku='T4',count=1,memory=16000,start=200,end=300,
                 max_charge=2000,regions=[],datasets=['train'],exclude_clusters=[],now=100)
        self.b.federation.reserve('alice','hold',**req)
        event=self.intake.accept(self.receipt,now=150)
        self.assertEqual(self.b.get('alice',cmd['id'])['state'],'draining')
        with self.cap.tx() as c:
            self.assertTrue(self.b.federation.blocked(c,ready['cluster'],ready['pool']))
            self.assertEqual(c.execute('SELECT incident FROM federation_quarantine').fetchone()[0],event['incident'])
            self.assertEqual(c.execute('SELECT state FROM federation_hold').fetchone()[0],'held')
        binding=WorkloadBinding(self.cap)
        for cluster,rate in [('backup-expensive',9),('backup-cheap',5)]:
            self.b.federation.observe(cluster,'pool','us','onprem','nvidia.com/gpu','T4',
                                      2,16000,rate,150,True,['train'],150)
            binding.node(cluster,'pool','node')
            binding.namespace('alice',cluster,'alice')
        work=self.intake.pending(now=150)[0]['holds'][0]
        self.assertEqual(work['id'],'hold')
        self.assertEqual([c['cluster'] for c in work['replacement_candidates']],
                         ['backup-cheap','backup-expensive'])
        self.assertTrue(work['replacement_advisory_only'])
        self.assertEqual(self.b.federation.get('alice','hold')['state'],'held')
        self.assertEqual(self.intake.accept(dict(self.receipt,observed=151),now=151),event)
        with self.assertRaises(ValueError):
            self.intake.accept(dict(self.receipt,kind='Reboot'),now=150)

    def test_wrong_scope_uid_name_or_stale_does_not_fence(self):
        cmd,_=self.allocation('gcp')
        for changes in ({'scope':'other/zone'},{'uid':'999'},{'name':'other'},{'observed':80},{'observed':151}):
            with self.assertRaises(ValueError):
                self.intake.accept(dict(self.receipt,**changes),now=150)
        self.assertEqual(self.b.get('alice',cmd['id'])['state'],'ready')
        self.assertEqual(self.intake.pending(now=150),[])
        self.intake.accept(self.receipt,now=150)
        self.assertEqual(self.b.get('alice',cmd['id'])['state'],'draining')

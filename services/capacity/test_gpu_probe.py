import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bursting import Bursting
from capacity import Capacity
from gpu_inventory import collect, configmap, parse_devices
from gpu_probe import GPUProbe, ProbeClient, cloud_identity, receipt_name
from workload_binding import WorkloadBinding


UUID='GPU-12345678-1234-1234-1234-123456789abc'


class FakeKube:
    def __init__(self,receipt):
        self.receipt=receipt
        self.node={'metadata':{'name':'node-a','uid':'uid-a','resourceVersion':'42'},
                   'spec':{'providerID':receipt['provider_id'],'taints':[{'key':'gryvia.io/dedicated','value':'alice','effect':'NoSchedule'}]},
                   'status':{'capacity':{'nvidia.com/gpu':'1'},'allocatable':{'nvidia.com/gpu':'1'},
                             'conditions':[{'type':'Ready','status':'True'}]}}
        self.pods=[]
        self.cordons=0
    def inventory(self,namespace,instance):
        return self.receipt
    def get_node(self,name):
        return self.node
    def pods_on(self,node):
        return self.pods
    def cordon(self,node):
        self.cordons+=1
        self.node['spec']['unschedulable']=True


class ProbeTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
        self.b=Bursting(self.store);self.binding=WorkloadBinding(self.store)
        self.b.federation.policy('alice',4,['eu'])
        self.b.offer('gpu','aws','eu','nvidia.com/gpu','H100',80000,10,4,30,False,['train'])
        self.b.create('alice','a',resource='nvidia.com/gpu',sku='H100',count=1,memory=80000,
                      start=200,end=300,max_charge=10000,regions=[],datasets=['train'],
                      exclude_clusters=[],allow_spot=False,now=100)
        self.identity=dict(instance='aws-instance',expected_pool='aws-instance',expected_cluster='cluster-a',
                           ec2_instance='i-123',aws_region='eu-west-1')
        self.evidence=dict(instance='aws-instance',cluster='cluster-a',pool='aws-instance',
                           tenant='alice',node='node-a',node_uid='uid-a',provider_id='aws:///eu-west-1a/i-123',
                           cloud_uid='i-123',exclusive=True,observed=170,datasets=['train'],
                           devices=[dict(uuid=UUID,name='NVIDIA H100',memory_mib=81559)])
        self.client=FakeKube(self.evidence)
        self.probe=GPUProbe(self.store,self.client,dict(cluster='cluster-a',attestation_namespace='inventory',
                    gpu_names={'H100':'NVIDIA H100'},cordon_on_drain=True,system_daemonsets=['kube-system/plugin']),
                    clock=lambda:170)

    def command(self,action='inventory'):
        return dict(self.b.commands(now=170)[0],**self.identity,probe_action=action)

    def ready(self):
        receipt=self.probe.reconcile(self.command())
        self.assertEqual(receipt['status'],'ready')
        self.b.ready('alice','a',now=170,**{k:receipt[k] for k in
                    ('instance','cluster','pool','observed','node','node_uid','provider_id')})
        return receipt

    def test_atomic_registration_and_replay(self):
        receipt=self.ready()
        self.b.verify_node_identity('cluster-a','aws-instance',receipt)
        with self.store.tx() as c:
            self.assertEqual(tuple(c.execute('SELECT node_uid,provider_id FROM workload_node_identity').fetchone()),
                             ('uid-a','aws:///eu-west-1a/i-123'))
        with self.assertRaises(ValueError):
            self.b.verify_node_identity('cluster-a','aws-instance',dict(receipt,node_uid='replacement'))
        with self.assertRaises(ValueError):
            self.b.ready('alice','a',instance='aws-instance',cluster='cluster-a',pool='aws-instance',
                         observed=170,now=170,node='node-a',node_uid='replacement',provider_id=receipt['provider_id'])

    def test_stale_wrong_shape_and_missing_taint(self):
        cmd=self.command()
        self.evidence['observed']=139
        self.assertEqual(self.probe.reconcile(cmd)['status'],'pending')
        self.evidence['observed']=170
        self.client.node['status']['allocatable']['nvidia.com/gpu']='2'
        self.assertEqual(self.probe.reconcile(cmd)['status'],'pending')
        self.client.node['status']['allocatable']['nvidia.com/gpu']='1'
        self.client.node['spec']['taints']=[]
        self.assertEqual(self.probe.reconcile(cmd)['status'],'pending')

    def test_required_native_bootstrap_receipt(self):
        expected=dict(driver_version='570.1.2',plugin_uid='plugin-uid',plugin_image='plugin@sha256:'+'a'*64)
        self.probe.config['bootstrap_required']={'H100':expected}
        cmd=self.command()
        self.assertEqual(self.probe.reconcile(cmd)['status'],'pending')
        self.evidence['bootstrap']=dict(expected,provider='aws')
        self.assertEqual(self.probe.reconcile(cmd)['status'],'ready')
        self.evidence['bootstrap']['driver_version']='wrong'
        self.assertEqual(self.probe.reconcile(cmd)['status'],'pending')

    def test_wrong_node_uid_and_offer(self):
        cmd=self.command()
        with self.assertRaises(ValueError):
            self.probe.reconcile(dict(cmd,count=2))
        self.client.node['metadata']['uid']='replacement'
        with self.assertRaises(ValueError):
            self.probe.reconcile(cmd)

    def test_unknown_pod_and_gpu_daemonset(self):
        cmd=self.command()
        pod={'metadata':{'namespace':'kube-system','ownerReferences':[{'controller':True,'kind':'DaemonSet','name':'plugin','uid':'ds'}]},
             'spec':{'nodeName':'node-a','containers':[{'resources':{'limits':{'nvidia.com/gpu':'1'}}}]},
             'status':{'phase':'Running'}}
        self.client.pods=[pod]
        self.assertEqual(self.probe.reconcile(cmd)['status'],'pending')
        pod['spec']['containers'][0]['resources']={}
        self.assertEqual(self.probe.reconcile(cmd)['status'],'ready')
        pod['metadata']['ownerReferences'][0]['name']='unknown'
        self.assertEqual(self.probe.reconcile(cmd)['status'],'pending')

    def test_cordon_before_confirmed_drain(self):
        self.ready()
        self.b.drain('alice','a',now=170)
        self.client.pods=[{'metadata':{'namespace':'tenant','ownerReferences':[]},'spec':{'nodeName':'node-a'}}]
        self.assertEqual(self.probe.reconcile(self.command('drain'))['status'],'pending')
        self.assertEqual(self.client.cordons,1)
        self.client.pods=[]
        self.assertTrue(self.probe.reconcile(self.command('drain'))['confirmed_no_workloads'])
        self.assertEqual(self.client.cordons,1)

    def test_cloud_identity(self):
        self.assertTrue(cloud_identity(dict(provider='gcp',cloud_scope='project/zone',cloud_uid='42',cloud_resource='vm'),
                                       'gce://project/zone/vm','42'))
        self.assertFalse(cloud_identity(dict(provider='gcp',cloud_scope='project/zone',cloud_uid='42',cloud_resource='vm'),
                                       'gce://project/zone/vm','43'))
        self.assertTrue(cloud_identity(dict(provider='azure',cloud_scope='sub/group/eu',cloud_uid='uid',cloud_resource='vm'),
              'azure:///subscriptions/sub/resourceGroups/group/providers/Microsoft.Compute/virtualMachines/vm','uid'))

    def test_inventory_collector_and_configmap(self):
        self.assertEqual(parse_devices(UUID+', NVIDIA H100, 81559')[0]['memory_mib'],81559)
        with self.assertRaises(ValueError):
            parse_devices(UUID+', NVIDIA H100, 81559\n'+UUID+', NVIDIA H100, 81559')
        path=self.store.path.parent/'dataset';path.write_bytes(b'weights')
        identity={k:v for k,v in self.evidence.items() if k not in ('devices','datasets','observed')}
        result=collect(dict(identity=identity,datasets={'train':{'path':str(path),'sha256':hashlib.sha256(b'weights').hexdigest()}}),
                       runner=lambda *a,**kw:SimpleNamespace(stdout=UUID+', NVIDIA H100, 81559'),clock=lambda:170)
        self.assertEqual(result['datasets'],['train'])
        self.assertEqual(configmap('inventory',result)['metadata']['name'],receipt_name('aws-instance'))

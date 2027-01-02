import copy
import hashlib
import unittest
from types import SimpleNamespace

from bursting import canonical
from gpu_bootstrap import AWSMetadata, Bootstrap, BootstrapClient, driver_inventory, metadata_identity, plugin_manifest
from gpu_probe import receipt_name
from kube_executor import KubeError

UUID='GPU-12345678-1234-1234-1234-123456789abc'
TOKEN='b'*64
IMAGE='registry.example/nvidia-plugin@sha256:'+'a'*64


class Metadata:
    def __init__(self,values):
        self.values=values
    def read(self,key):
        return self.values[key]


class Client:
    def __init__(self,cfg):
        self.node={'metadata':{'name':'gpu-node','uid':'node-uid','labels':{'gryvia.io/whole-gpu':'true','kubernetes.io/hostname':'gpu-node'}},
                   'spec':{'providerID':'aws:///eu-west-1a/i-12345678','taints':[{'key':'gryvia.io/dedicated','value':'alice','effect':'NoSchedule'}]},
                   'status':{'conditions':[{'type':'Ready','status':'True'}],
                             'capacity':{'nvidia.com/gpu':'1'},'allocatable':{'nvidia.com/gpu':'1'}}}
        spec=plugin_manifest(cfg['plugin'])['spec']['template']['spec']
        self.pod={'metadata':{'namespace':'kube-system','uid':'plugin-pod','ownerReferences':[{'controller':True,'kind':'DaemonSet','name':'nvidia-plugin','uid':'plugin-uid'}]},
                  'spec':dict(spec,nodeName='gpu-node'),
                  'status':{'phase':'Running','containerStatuses':[{'name':'device-plugin','imageID':'docker-pullable://'+IMAGE,'ready':True}]}}
    def get_node(self,node):
        return copy.deepcopy(self.node)
    def pods_on(self,node):
        return [copy.deepcopy(self.pod)]


class BootstrapTest(unittest.TestCase):
    def setUp(self):
        self.cfg=dict(provider='aws',scope='123456789012/eu-west-1',cloud_uid='i-12345678',
                      instance='aws-123456789012-eu-west-1-i-12345678',cluster='cluster',tenant='alice',
                      node='gpu-node',node_uid='node-uid',exclusive=True,
                      gpu=dict(count=1,name='NVIDIA H100',memory_mib=80000,driver_version='570.1.2'),
                      plugin=dict(namespace='kube-system',name='nvidia-plugin',uid='plugin-uid',image=IMAGE,runtime_class='nvidia'))
        self.meta=Metadata({'identity':dict(accountId='123456789012',region='eu-west-1',availabilityZone='eu-west-1a',instanceId='i-12345678')})
        self.client=Client(self.cfg)
        self.mig='Disabled'

    def runner(self,argv,**kwargs):
        if 'driver_version' in argv[1]:
            return SimpleNamespace(stdout=UUID+', 570.1.2, Disabled, '+self.mig)
        return SimpleNamespace(stdout=UUID+', NVIDIA H100, 81559')

    def probe(self):
        return Bootstrap(self.cfg,self.client,self.meta,runner=self.runner,clock=lambda:100).reconcile()

    def test_verified_inventory(self):
        result=self.probe()
        self.assertEqual(result['cloud_uid'],'i-12345678')
        self.assertEqual(result['devices'][0]['uuid'],UUID)
        self.assertEqual(result['bootstrap']['plugin_uid'],'plugin-uid')
        self.assertEqual(result['bootstrap']['driver_version'],'570.1.2')

    def test_wrong_identity_and_node_replacement(self):
        self.meta.values['identity']['instanceId']='i-87654321'
        with self.assertRaises(ValueError):
            self.probe()
        self.meta.values['identity']['instanceId']='i-12345678'
        self.client.node['metadata']['uid']='replaced'
        with self.assertRaises(ValueError):
            self.probe()

    def test_driver_mig_and_plugin_mismatch(self):
        self.mig='Enabled'
        with self.assertRaises(ValueError):
            self.probe()
        self.mig='Disabled'
        self.client.pod['status']['containerStatuses'][0]['imageID']='sha256:'+'f'*64
        with self.assertRaises(ValueError):
            self.probe()

    def test_missing_taint_and_plugin_gpu_count(self):
        self.client.node['spec']['taints']=[]
        with self.assertRaises(ValueError):
            self.probe()
        self.client.node['spec']['taints']=[{'key':'gryvia.io/dedicated','value':'alice','effect':'NoSchedule'}]
        self.client.node['status']['allocatable']['nvidia.com/gpu']='2'
        with self.assertRaises(ValueError):
            self.probe()

    def test_azure_and_gcp_metadata(self):
        sub='12345678-1234-1234-1234-123456789012'
        uid='11111111-1111-1111-1111-111111111111'
        scope=sub+'/rg/eastus'
        instance='azure-'+hashlib.sha256(canonical([scope,TOKEN,uid]).encode()).hexdigest()
        meta=Metadata({'identity':dict(vmId=uid,subscriptionId=sub,resourceGroupName='RG',location='eastus',name='gryvia-'+TOKEN[:48])})
        result=metadata_identity(dict(provider='azure',scope=scope,launch_token=TOKEN,instance=instance,cloud_uid=uid),meta)
        self.assertEqual(result['instance'],instance)
        scope='proj/us-central1-a';uid='123456'
        instance='gcp-'+hashlib.sha256(canonical([scope,TOKEN,uid]).encode()).hexdigest()
        meta=Metadata({'id':uid,'name':'gryvia-'+TOKEN[:48],'project':'proj','zone':'projects/12/zones/us-central1-a'})
        self.assertEqual(metadata_identity(dict(provider='gcp',scope=scope,launch_token=TOKEN,instance=instance,cloud_uid=uid),meta)['instance'],instance)

    def test_imdsv2_only(self):
        calls=[]
        aws=AWSMetadata()
        def request(path,method,headers):
            calls.append((path,method,headers))
            return b'token' if method=='PUT' else b'{"instanceId":"i-abc"}'
        aws._request=request
        self.assertEqual(aws.read('identity')['instanceId'],'i-abc')
        self.assertEqual(calls[0][1],'PUT')
        self.assertEqual(calls[1][2],{'X-aws-ec2-metadata-token':'token'})

    def test_digest_pinned_plugin(self):
        with self.assertRaises(ValueError):
            plugin_manifest(dict(self.cfg['plugin'],image='plugin:latest'))
        pod=plugin_manifest(self.cfg['plugin'])['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['nodeSelector'],{'gryvia.io/whole-gpu':'true'})
        self.assertEqual(pod['containers'][0]['env'][0]['value'],'none')

    def test_inventory_publication_precondition(self):
        evidence=self.probe()
        name=receipt_name(evidence['instance'])
        obj={'metadata':{'name':name,'namespace':'inventory','uid':'inventory-uid','resourceVersion':'5',
                         'annotations':{'gryvia.io/instance':evidence['instance']}}}
        client=object.__new__(BootstrapClient)
        client.namespaces={'inventory'}
        calls=[]
        def request(method,path,body=None,**kwargs):
            calls.append((method,path,body,kwargs))
            return obj
        client._request=request
        client.publish('inventory',evidence,'inventory-uid')
        self.assertEqual(calls[-1][2][0]['value'],'inventory-uid')
        self.assertEqual(calls[-1][2][1]['value'],'5')
        obj['metadata']['uid']='recreated'
        with self.assertRaises(KubeError):
            client.publish('inventory',evidence,'inventory-uid')
        self.assertEqual(sum(x[0]=='PATCH' for x in calls),1)

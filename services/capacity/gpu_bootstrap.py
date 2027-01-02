"""Opt-in whole-GPU bootstrap: independently verify metadata, driver and plugin.

Run on an administrator-provisioned Linux GPU host. Never install packages,
change MIG mode, join a cluster, or elevate a tenant workload.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, build_opener, ProxyHandler

from bursting import canonical
from capacity import integer
from cloud_interruptions import Metadata, NoRedirect
from federated import label
from gpu_inventory import collect, configmap, UUID
from gpu_probe import ProbeClient, quantity, receipt_name
from kube_executor import KubeError
from runtime import DNS, IMAGE, NODE


class AWSMetadata:
    def __init__(self):
        self.opener=build_opener(ProxyHandler({}),NoRedirect())

    def _request(self,path,method,headers):
        req=Request('http://169.254.169.254'+path,method=method,headers=headers)
        with self.opener.open(req,timeout=3) as response:
            data=response.read(65537)
        if not data or len(data)>65536:
            raise ValueError('invalid IMDS response')
        return data

    def read(self,key):
        if key!='identity':
            raise ValueError('unknown metadata key')
        token=self._request('/latest/api/token','PUT',{'X-aws-ec2-metadata-token-ttl-seconds':'60'}).decode()
        if not token or any(c.isspace() for c in token):
            raise ValueError('invalid IMDSv2 token')
        return json.loads(self._request('/latest/dynamic/instance-identity/document','GET',
                                        {'X-aws-ec2-metadata-token':token}))


def metadata_identity(config,metadata):
    """Pin provisioned scope and derive the same instance ID as adapters."""
    provider=config['provider']
    if provider=='aws':
        m=metadata.read('identity')
        account,region,az,uid=(m[k] for k in ('accountId','region','availabilityZone','instanceId'))
        if (not re.fullmatch(r'[0-9]{12}',account) or not re.fullmatch(r'[a-z]{2}-[a-z0-9-]+-[0-9]+',region)
                or not re.fullmatch(re.escape(region)+r'[a-z]',az) or not re.fullmatch(r'i-[0-9a-f]{8,17}',uid)
                or config['scope']!=account+'/'+region):
            raise ValueError('AWS metadata identity mismatch')
        instance='aws-'+account+'-'+region+'-'+uid
        provider_id='aws:///'+az+'/'+uid
    elif provider in ('azure','gcp'):
        token=config['launch_token']
        if not re.fullmatch(r'[0-9a-f]{64}',token):
            raise ValueError('invalid launch token')
        expected_name='gryvia-'+token[:48]
        if provider=='azure':
            m=metadata.read('identity')
            uid=str(uuid.UUID(m['vmId']))
            subscription,group,location=(label(m[k]) for k in ('subscriptionId','resourceGroupName','location'))
            scope='/'.join((str(uuid.UUID(subscription)),group,location))
            if scope.lower()!=config['scope'].lower() or m['name'].lower()!=expected_name:
                raise ValueError('Azure metadata identity mismatch')
            provider_id='azure:///subscriptions/'+str(uuid.UUID(subscription))+'/resourceGroups/'+group+'/providers/Microsoft.Compute/virtualMachines/'+m['name']
        else:
            uid=metadata.read('id')
            project=label(metadata.read('project'))
            zone=metadata.read('zone').split('/')
            if (len(zone)!=4 or zone[0]!='projects' or zone[2]!='zones'
                    or not re.fullmatch(r'[0-9]{1,32}',uid)
                    or metadata.read('name')!=expected_name):
                raise ValueError('GCP metadata identity mismatch')
            scope=project+'/'+label(zone[3])
            if scope!=config['scope']:
                raise ValueError('GCP metadata scope mismatch')
            provider_id='gce://'+scope+'/'+expected_name
        instance=provider+'-'+hashlib.sha256(canonical([config['scope'],token,uid]).encode()).hexdigest()
    else:
        raise ValueError('unsupported cloud provider')
    if config['instance']!=instance or config['cloud_uid']!=uid:
        raise ValueError('provisioned instance does not match metadata')
    return dict(instance=instance,cloud_uid=uid,provider_id=provider_id)


def driver_inventory(expected,runner=subprocess.run):
    """Query physical UUID, driver version and current/pending MIG mode."""
    result=runner(['/usr/bin/nvidia-smi','--query-gpu=uuid,driver_version,mig.mode.current,mig.mode.pending',
                   '--format=csv,noheader,nounits'],capture_output=True,text=True,check=True,timeout=10)
    if len(result.stdout)>65536:
        raise ValueError('oversized driver inventory')
    want=expected['driver_version']
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){1,3}',want):
        raise ValueError('pin the tested driver version')
    seen=set()
    for row in csv.reader(io.StringIO(result.stdout),skipinitialspace=True):
        if len(row)!=4:
            raise ValueError('invalid driver row')
        ident,version,current,pending=(v.strip() for v in row)
        if (not UUID.fullmatch(ident) or ident.lower() in seen or version!=want or
                current not in ('Disabled','[N/A]','N/A','[Not Supported]') or
                pending not in ('Disabled','[N/A]','N/A','[Not Supported]')):
            raise ValueError('driver mismatch, duplicate GPU or MIG enabled/pending')
        seen.add(ident.lower())
    if len(seen)!=integer(expected['count'],1,128):
        raise ValueError('driver GPU count mismatch')
    return seen


def plugin_manifest(config):
    """Render a dedicated, digest-pinned NVIDIA device-plugin DaemonSet."""
    ns,name=config['namespace'],config['name']
    if not DNS.fullmatch(ns) or not DNS.fullmatch(name) or not IMAGE.fullmatch(config['image']):
        raise ValueError('invalid or unpinned device plugin')
    if not DNS.fullmatch(config['runtime_class']):
        raise ValueError('approved NVIDIA RuntimeClass required')
    labels={'app.kubernetes.io/name':name,'app.kubernetes.io/managed-by':'gryvia'}
    return {'apiVersion':'apps/v1','kind':'DaemonSet','metadata':{'namespace':ns,'name':name},
            'spec':{'selector':{'matchLabels':labels},'template':{'metadata':{'labels':labels},
                    'spec':{'nodeSelector':{'gryvia.io/whole-gpu':'true'},'runtimeClassName':config['runtime_class'],
                            'automountServiceAccountToken':False,
                            'tolerations':[{'key':'gryvia.io/dedicated','operator':'Exists','effect':'NoSchedule'}],
                            'containers':[{'name':'device-plugin','image':config['image'],
                                'env':[{'name':'MIG_STRATEGY','value':'none'},
                                       {'name':'FAIL_ON_INIT_ERROR','value':'true'},
                                       {'name':'DEVICE_ID_STRATEGY','value':'uuid'},
                                       {'name':'DEVICE_LIST_STRATEGY','value':'envvar'}],
                                'securityContext':{'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']}},
                                'volumeMounts':[{'name':'device-plugin','mountPath':'/var/lib/kubelet/device-plugins'}]}],
                            'volumes':[{'name':'device-plugin','hostPath':{'path':'/var/lib/kubelet/device-plugins','type':'Directory'}}]}}}}


class BootstrapClient(ProbeClient):
    def publish(self,namespace,evidence,expected_uid):
        """Update only a precreated, pinned, per-instance ConfigMap."""
        if namespace not in self.namespaces:
            raise KubeError('inventory namespace not allowed')
        name=receipt_name(evidence['instance'])
        path='/api/v1/namespaces/'+quote(namespace,safe='')+'/configmaps/'+name
        obj=self._request('GET',path)
        meta=obj['metadata']
        if (meta['uid']!=expected_uid or meta['name']!=name or meta['namespace']!=namespace
                or meta.get('deletionTimestamp') or meta.get('annotations',{}).get('gryvia.io/instance')!=evidence['instance']):
            raise KubeError('inventory ConfigMap identity mismatch')
        data=obj.get('data',{})
        if 'inventory.json' in data:
            old=json.loads(data['inventory.json'])
            keys=('instance','cluster','pool','tenant','node','node_uid','provider_id','cloud_uid')
            if any(old[k]!=evidence[k] for k in keys) or old['observed']>evidence['observed']:
                raise KubeError('inventory identity or observation rollback')
            if old['observed']==evidence['observed']:
                if old==evidence:
                    return
                raise KubeError('conflicting same-time observation')
        patch=[{'op':'test','path':'/metadata/uid','value':expected_uid},
               {'op':'test','path':'/metadata/resourceVersion','value':meta['resourceVersion']},
               {'op':'add','path':'/data','value':dict(data,**{'inventory.json':canonical(evidence)})}]
        self._request('PATCH',path,patch,content_type='application/json-patch+json')


class Bootstrap:
    def __init__(self,config,client,metadata,runner=subprocess.run,clock=time.time):
        self.config,self.client,self.metadata,self.runner,self.clock=config,client,metadata,runner,clock

    def _node(self,identity):
        cfg=self.config
        node=self.client.get_node(cfg['node'])
        if not node:
            raise ValueError('node not registered yet')
        meta,spec=node['metadata'],node['spec']
        actual=spec.get('providerID','')
        if (meta['name']!=cfg['node'] or meta['uid']!=cfg['node_uid'] or meta.get('deletionTimestamp')
                or (actual.lower()!=identity['provider_id'].lower() if cfg['provider']=='azure'
                    else actual!=identity['provider_id'])):
            raise ValueError('live node identity mismatch')
        if (spec.get('unschedulable') or meta.get('labels',{}).get('gryvia.io/whole-gpu')!='true'
                or meta.get('labels',{}).get('kubernetes.io/hostname')!=cfg['node']
                or not any(c.get('type')=='Ready' and c.get('status')=='True' for c in node['status'].get('conditions',[]))):
            raise ValueError('node not ready or not opted in')
        dedicated=[t for t in spec.get('taints',[]) if t.get('key')=='gryvia.io/dedicated']
        if not (len(dedicated)==1 and dedicated[0].get('value')==cfg['tenant'] and dedicated[0].get('effect')=='NoSchedule'):
            raise ValueError('wrong dedicated tenant taint')
        for field in ('capacity','allocatable'):
            resources=node['status'][field]
            if quantity(resources.get('nvidia.com/gpu','0'))!=cfg['gpu']['count'] or any(
                    quantity(v)>0 for k,v in resources.items() if k.startswith('nvidia.com/mig-')):
                raise ValueError('device plugin capacity not ready')
        return actual

    def _plugin(self):
        cfg=self.config['plugin']
        desired_spec=plugin_manifest(cfg)['spec']['template']['spec']
        desired=desired_spec['containers'][0]
        matching=[]
        for pod in self.client.pods_on(self.config['node']):
            meta,spec,status=pod['metadata'],pod['spec'],pod.get('status',{})
            owners=[x for x in meta.get('ownerReferences',[]) if x.get('controller') is True]
            if (spec.get('nodeName')!=self.config['node'] or meta.get('namespace')!=cfg['namespace']
                    or len(owners)!=1 or owners[0].get('kind')!='DaemonSet'
                    or owners[0].get('name')!=cfg['name'] or owners[0].get('uid')!=cfg['uid']
                    or meta.get('deletionTimestamp') or status.get('phase')!='Running'):
                continue
            containers=spec.get('containers',[])
            if (len(containers)!=1 or any(containers[0].get(k)!=desired[k] for k in ('name','image','env'))
                    or containers[0].get('args') or containers[0].get('command') or containers[0].get('envFrom')
                    or spec.get('runtimeClassName')!=cfg['runtime_class']
                    or spec.get('automountServiceAccountToken') is not False
                    or containers[0].get('volumeMounts')!=desired['volumeMounts']
                    or containers[0].get('securityContext')!=desired['securityContext']
                    or spec.get('volumes')!=desired_spec['volumes']):
                continue
            statuses=status.get('containerStatuses',[])
            if len(statuses)!=1 or statuses[0].get('name')!='device-plugin' or statuses[0].get('ready') is not True:
                continue
            digest=cfg['image'].rsplit('@',1)[1]
            image_id=statuses[0].get('imageID','')
            if not (image_id==digest or image_id.endswith('@'+digest)):
                continue
            matching.append(meta['uid'])
        if len(matching)!=1:
            raise ValueError('unique pinned ready device-plugin Pod required')

    def reconcile(self):
        cfg=self.config
        for k in ('cluster','tenant','node_uid'):
            label(cfg[k])
        if not NODE.fullmatch(cfg['node']) or not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?',cfg['tenant']):
            raise ValueError('invalid node or tenant taint value')
        identity=metadata_identity(cfg,self.metadata)
        actual=self._node(identity)
        self._plugin()
        driver_ids=driver_inventory(cfg['gpu'],self.runner)
        evidence=collect(dict(identity=dict(identity,provider_id=actual,pool=identity['instance'],
                         cluster=cfg['cluster'],tenant=cfg['tenant'],node=cfg['node'],node_uid=cfg['node_uid'],
                         exclusive=cfg['exclusive']),datasets=cfg.get('datasets',{})),runner=self.runner,clock=self.clock)
        if (driver_ids!={d['uuid'].lower() for d in evidence['devices']} or
                any(d['name']!=cfg['gpu']['name'] or d['memory_mib']<integer(cfg['gpu']['memory_mib'])
                    for d in evidence['devices']) or not set(cfg.get('datasets',{})).issubset(evidence['datasets'])):
            raise ValueError('GPU or dataset shape mismatch')
        # Recheck volatile cluster state after host inventory computation.
        self._node(identity)
        self._plugin()
        evidence['bootstrap']=dict(provider=cfg['provider'],driver_version=cfg['gpu']['driver_version'],
                                   plugin_uid=label(cfg['plugin']['uid']),plugin_image=cfg['plugin']['image'])
        return evidence


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',required=True)
    p.add_argument('action',choices=('plugin-manifest','check','publish'))
    args=p.parse_args()
    try:
        conf=json.loads(Path(args.config).read_text())
        if args.action=='plugin-manifest':
            print(json.dumps(plugin_manifest(conf['plugin'])))
            return 0
        client=BootstrapClient(**conf['kubernetes'])
        source=AWSMetadata() if conf['provider']=='aws' else Metadata(conf['provider'])
        evidence=Bootstrap(conf,client,source).reconcile()
        if args.action=='publish':
            client.publish(conf['attestation_namespace'],evidence,label(conf['inventory_uid']))
            print(json.dumps({'published':True,'instance':evidence['instance'],'observed':evidence['observed']}))
        else:
            print(json.dumps(configmap(conf['attestation_namespace'],evidence)))
    except Exception:
        print('GPU bootstrap not ready; inspect protected operator logs',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

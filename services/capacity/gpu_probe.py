"""Kubernetes cloud burst inventory and drain probe.

Read protected host inventory ConfigMaps and live Node/Pod API state.
Never infer accelerator memory or immutable cloud UID from Node labels.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from capacity import Capacity, integer
from federated import label
from kube_executor import KubeClient, KubeError
from runtime import DNS
from bursting import canonical


def receipt_name(instance):
    return 'gryvia-gpu-'+hashlib.sha256(label(instance).encode()).hexdigest()[:48]


def quantity(value):
    # Extended accelerator resources are integral; do not round or parse
    # memory/CPU SI suffixes as GPUs.
    if type(value) is int and value>=0:
        return value
    if isinstance(value,str) and re.fullmatch(r'0|[1-9][0-9]{0,8}',value):
        return int(value)
    raise ValueError('nonintegral GPU resource quantity')


def cloud_identity(cmd,provider_id,cloud_uid):
    if not isinstance(provider_id,str):
        return False
    if cmd['provider']=='aws':
        ident=cmd['ec2_instance']
        return (cloud_uid==ident and re.fullmatch(r'aws:///'+re.escape(cmd['aws_region'])+
                r'[a-z]/'+re.escape(ident),provider_id) is not None)
    if cmd['provider']=='azure':
        subscription,group,location=cmd['cloud_scope'].split('/')
        expected='azure:///subscriptions/'+subscription+'/resourceGroups/'+group+'/providers/Microsoft.Compute/virtualMachines/'+cmd['cloud_resource']
        return cloud_uid==cmd['cloud_uid'] and provider_id.lower()==expected.lower()
    if cmd['provider']=='gcp':
        project,zone=cmd['cloud_scope'].split('/')
        return cloud_uid==cmd['cloud_uid'] and provider_id=='gce://'+project+'/'+zone+'/'+cmd['cloud_resource']
    return False


class ProbeClient(KubeClient):
    def inventory(self,namespace,instance):
        if namespace not in self.namespaces:
            raise KubeError('attestation namespace not allowed')
        path='/api/v1/namespaces/'+quote(namespace,safe='')+'/configmaps/'+receipt_name(instance)
        obj=self._request('GET',path,not_found=True)
        if not obj:
            return None
        meta=obj['metadata']
        if meta.get('name')!=receipt_name(instance) or meta.get('namespace')!=namespace or meta.get('deletionTimestamp'):
            raise KubeError('inventory receipt identity mismatch')
        return json.loads(obj['data']['inventory.json'])

    def pods_on(self,node):
        items=[]; cursor=''; seen=set()
        for _ in range(100):
            query={'fieldSelector':'spec.nodeName='+node,'limit':200}
            if cursor:
                query['continue']=cursor
            page=self._request('GET','/api/v1/pods?'+urlencode(query))
            if not isinstance(page.get('items'),list):
                raise KubeError('invalid Pod list')
            items.extend(page['items'])
            cursor=page.get('metadata',{}).get('continue','')
            if not cursor:
                return items
            if cursor in seen:
                raise KubeError('invalid Pod pagination')
            seen.add(cursor)
        raise KubeError('Pod list exceeds bound')

    def cordon(self,node):
        meta=node['metadata']
        # Object UID and resourceVersion preconditions protect replacement
        # nodes and concurrent updates; no blind name-based patch.
        return self._request('PATCH','/api/v1/nodes/'+quote(meta['name'],safe=''),[
            {'op':'test','path':'/metadata/uid','value':meta['uid']},
            {'op':'test','path':'/metadata/resourceVersion','value':meta['resourceVersion']},
            {'op':'add','path':'/spec/unschedulable','value':True}],
            content_type='application/json-patch+json')


class GPUProbe:
    def __init__(self,store,client,config,clock=None):
        self.store,self.client,self.config=store,client,config
        self.clock=clock or (lambda:int(time.time()))
        self.cluster=label(config['cluster'])
        self.namespace=config['attestation_namespace']
        if not isinstance(self.namespace,str) or not DNS.fullmatch(self.namespace):
            raise ValueError('invalid attestation namespace')
        self.system=set(config.get('system_daemonsets',[]))

    def _ledger(self,cmd):
        with self.store.tx() as c:
            intent=c.execute('SELECT b.*,o.provider,o.region,o.resource,o.sku,o.memory,o.datasets AS offer_datasets FROM burst_intent b JOIN burst_offer o ON o.id=b.offer WHERE b.tenant=? AND b.id=?',(cmd['tenant'],cmd['id'])).fetchone()
            if not intent or intent['state'] not in ('pending','ready','draining'):
                raise ValueError('unknown or inactive burst intent')
            if intent['instance'] is not None and intent['instance']!=cmd['instance']:
                raise ValueError('ledger cloud identity mismatch')
            if any(type(cmd[k]) is not type(intent[k]) or cmd[k]!=intent[k]
                   for k in ('provider','region','resource','sku','count','memory')) or cmd['offer_datasets']!=json.loads(intent['offer_datasets']):
                raise ValueError('ledger offer mismatch')
            pool=cmd['expected_pool']
            if pool!=cmd['instance'] or (intent['cluster'] is not None and
                    (intent['cluster'],intent['pool'])!=(self.cluster,pool)):
                raise ValueError('ledger pool identity mismatch')
            mapping=c.execute('''SELECT n.node,i.node_uid,i.provider_id FROM workload_node n
                JOIN workload_node_identity i ON i.cluster=n.cluster AND i.pool=n.pool
                WHERE n.cluster=? AND n.pool=?''',(self.cluster,pool)).fetchone()
            bindings=c.execute('''SELECT b.namespace,b.uid,b.state FROM workload_binding b
                JOIN federation_hold h ON h.tenant=b.tenant AND h.id=b.hold
                WHERE h.cluster=? AND h.pool=?''',(self.cluster,pool)).fetchall()
            return dict(intent),dict(mapping) if mapping else None,[dict(b) for b in bindings]

    def _receipt(self,cmd,require_fresh=True):
        evidence=self.client.inventory(self.namespace,cmd['instance'])
        if not isinstance(evidence,dict):
            return None
        now=self.clock()
        integer(evidence['observed'],0,now)
        if require_fresh and now-evidence['observed']>30:
            return None
        if (evidence['instance']!=cmd['instance'] or evidence['cluster']!=self.cluster
                or evidence['pool']!=cmd['expected_pool'] or evidence['tenant']!=cmd['tenant']
                or not cloud_identity(cmd,evidence['provider_id'],evidence['cloud_uid'])):
            raise ValueError('host receipt cloud identity mismatch')
        label(evidence['node_uid'])
        return evidence

    def _node(self,evidence,mapping):
        node=self.client.get_node(evidence['node'])
        if not node:
            return None
        meta=node['metadata']
        if (meta['name']!=evidence['node'] or meta['uid']!=evidence['node_uid']
                or node['spec'].get('providerID')!=evidence['provider_id']
                or meta.get('deletionTimestamp')):
            raise ValueError('live node identity mismatch')
        if mapping and (mapping['node'],mapping['node_uid'],mapping['provider_id'])!=(
                evidence['node'],evidence['node_uid'],evidence['provider_id']):
            raise ValueError('immutable node mapping mismatch')
        return node

    @staticmethod
    def _gpu_requests(pod):
        for c in pod.get('spec',{}).get('containers',[])+pod.get('spec',{}).get('initContainers',[])+pod.get('spec',{}).get('ephemeralContainers',[]):
            res=c.get('resources',{})
            for field in ('requests','limits'):
                if any(quantity(v)>0 for k,v in res.get(field,{}).items()
                       if k.startswith(('nvidia.com/','amd.com/','gpu.intel.com/'))):
                    return True
        return False

    def _pods_safe(self,node,bindings,drain):
        managed={(b['namespace'],b['uid']) for b in bindings if b['uid'] and b['state']=='submitted'}
        for pod in self.client.pods_on(node):
            if pod.get('spec',{}).get('nodeName')!=node:
                raise ValueError('Pod list selector mismatch')
            if pod.get('status',{}).get('phase') in ('Succeeded','Failed'):
                continue
            meta=pod['metadata']
            owners=[x for x in meta.get('ownerReferences',[]) if x.get('controller') is True]
            if len(owners)!=1:
                return False
            owner=owners[0]
            if (owner['kind']=='DaemonSet' and meta['namespace']+'/'+owner['name'] in self.system
                    and not self._gpu_requests(pod)):
                continue
            if not drain and owner['kind']=='Job' and (meta['namespace'],owner['uid']) in managed:
                continue
            return False
        return True

    def reconcile(self,cmd):
        action=cmd['probe_action']
        expected_action={'inventory':'provision','drain':'checkpoint-and-drain'}.get(action)
        ident=hashlib.sha256(canonical([label(cmd['tenant']),label(cmd['id']),expected_action]).encode()).hexdigest()
        if (not expected_action or cmd['command_id']!=ident or cmd['expected_cluster']!=self.cluster
                or cmd['resource']!='nvidia.com/gpu'):
            raise ValueError('invalid probe command')
        pending=dict(command_id=ident,instance=cmd['instance'],status='pending')
        intent,mapping,bindings=self._ledger(cmd)
        if (action=='drain' and intent['state']!='draining') or (action=='inventory' and intent['state'] not in ('pending','ready')):
            return pending
        evidence=self._receipt(cmd,require_fresh=action=='inventory')
        if not evidence:
            return pending
        node=self._node(evidence,mapping)
        if not node:
            return pending
        if action=='drain':
            if not mapping:
                # For a partial/unready allocation never blindly adopt a node
                # for destructive action. External drain attestation is needed.
                return pending
            if not node['spec'].get('unschedulable'):
                if self.config.get('cordon_on_drain') is not True:
                    return pending
                self.client.cordon(node)
                node=self._node(evidence,mapping)
                if not node or not node['spec'].get('unschedulable'):
                    return pending
            if any(b['state']!='finished' for b in bindings):
                return pending
            if not self._pods_safe(evidence['node'],bindings,True):
                return pending
            return dict(pending,status='drained',confirmed_no_workloads=True)
        if (node['spec'].get('unschedulable') or not any(c.get('type')=='Ready' and c.get('status')=='True'
                for c in node.get('status',{}).get('conditions',[]))):
            return pending
        if not any(t.get('key')=='gryvia.io/dedicated' and t.get('value')==cmd['tenant'] and t.get('effect')=='NoSchedule'
                   for t in node['spec'].get('taints',[])):
            return pending
        # Check both capacity and allocatable; a partially registered plugin
        # cannot advertise more GPU slots than the independently measured host.
        for field in ('capacity','allocatable'):
            resources=node['status'][field]
            if quantity(resources.get(cmd['resource'],'0'))!=cmd['count']:
                return pending
            if any(quantity(v)>0 for k,v in resources.items() if k.startswith('nvidia.com/mig-')):
                return pending
        # Opt-in policy for installations using the native bootstrap publisher.
        # The protected inventory namespace remains the trust boundary.
        if 'bootstrap_required' in self.config:
            expected_bootstrap=self.config['bootstrap_required'][cmd['sku']]
            if evidence.get('bootstrap')!=dict(expected_bootstrap,provider=cmd['provider']):
                return pending
        devices=evidence['devices']
        expected=self.config['gpu_names'][cmd['sku']]
        if (not isinstance(devices,list) or len(devices)!=cmd['count']
                or len({d['uuid'] for d in devices})!=len(devices)
                or any(not isinstance(d['uuid'],str) or not d['uuid'].startswith('GPU-')
                       or d['name']!=expected or integer(d['memory_mib'])<cmd['memory'] for d in devices)):
            return pending
        datasets=evidence['datasets']
        if (evidence.get('exclusive') is not True or not isinstance(datasets,list)
                or not all(isinstance(d,str) for d in datasets)
                or not set(cmd['offer_datasets']).issubset(datasets)
                or not self._pods_safe(evidence['node'],bindings,False)):
            return pending
        return dict(pending,status='ready',cluster=self.cluster,pool=cmd['expected_pool'],
                    observed=evidence['observed'],exclusive=True,datasets=datasets,node=evidence['node'],
                    node_uid=evidence['node_uid'],provider_id=evidence['provider_id'],
                    **{k:cmd[k] for k in ('provider','region','resource','sku','count','memory')})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',required=True)
    parser.add_argument('--config',required=True)
    args=parser.parse_args()
    try:
        cmd=json.loads(sys.stdin.read(65537))
        config=json.loads(Path(args.config).read_text())['clusters'][cmd['expected_cluster']]
        client=ProbeClient(**config['kubernetes'])
        store=Capacity(Path(args.db))
        # Ensure shared schema exists; no cloud calls or mutation on startup.
        from workload_binding import WorkloadBinding
        from bursting import Bursting
        WorkloadBinding(store); Bursting(store)
        print(json.dumps(GPUProbe(store,client,config).reconcile(cmd)))
    except Exception:
        print('GPU probe could not verify inventory or drain',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

"""Azure ARM and Google Compute Engine native REST burst adapters.

Optional SDK credentials, fixed HTTPS endpoints, operator-pinned resource
configuration, independently verified scheduler inventory and durable claims.
"""
import argparse
import hashlib
import json
import re
import ssl
import sys
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener, HTTPSHandler, ProxyHandler, HTTPRedirectHandler

from burst_worker import AdapterError, ExecutableAdapter
from bursting import Bursting, canonical
from capacity import Capacity, integer
from federated import label


def cid(command, action):
    return hashlib.sha256(canonical([label(command['tenant']),label(command['id']),action]).encode()).hexdigest()


def part(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',value):
        raise ValueError('invalid provider resource component')
    return quote(value,safe='')


def uuidstr(value):
    return str(uuid.UUID(value))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class Rest:
    def __init__(self,origin,credential,timeout=15):
        if origin not in ('https://management.azure.com','https://compute.googleapis.com'):
            raise ValueError('unsupported cloud origin')
        self.origin,self.credential=origin,credential
        self.timeout=integer(timeout,1,30)
        self.opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=ssl.create_default_context()))

    def request(self,method,path,body=None,headers=None,missing=False):
        if not path.startswith('/') or path.startswith('//'):
            raise AdapterError('invalid provider path')
        try:
            token=self.credential()
            if not isinstance(token,str) or not token or any(x.isspace() for x in token):
                raise AdapterError('invalid cloud token')
            req=Request(self.origin+path,method=method,data=json.dumps(body).encode() if body is not None else None,
                        headers=dict({'Authorization':'Bearer '+token,'Accept':'application/json',
                                      'Content-Type':'application/json'},**(headers or {})))
            with self.opener.open(req,timeout=self.timeout) as resp:
                raw=resp.read(4*1024*1024+1)
                if len(raw)>4*1024*1024:
                    raise AdapterError('oversized provider response')
                value=json.loads(raw) if raw else {}
                if not isinstance(value,dict):
                    raise AdapterError('invalid provider response')
                return resp.status,value
        except HTTPError as exc:
            if missing and exc.code==404:
                return 404,None
            raise AdapterError('cloud HTTP '+str(exc.code)) from None
        except (OSError,URLError,TypeError,ValueError) as exc:
            raise AdapterError('cloud request failed') from None


class Azure:
    provider='azure'
    version='2025-04-01'

    def __init__(self,config,rest):
        self.config,self.rest=config,rest
        self.subscription=uuidstr(config['subscription'])
        self.group=part(config['resource_group'])
        self.location=part(config['location'])
        self.scope=self.subscription+'/'+self.group+'/'+self.location
        self.base='/subscriptions/'+self.subscription+'/resourceGroups/'+self.group
        self.vm_base=self.base+'/providers/Microsoft.Compute/virtualMachines/'

    def path(self,name):
        return self.vm_base+part(name)+'?api-version='+self.version

    def name(self,token):
        return 'gryvia-'+token[:48]

    def _resource(self,value,kind):
        # Only preapproved resources in the pinned subscription. No URL or
        # externally controlled host is accepted.
        if not isinstance(value,str) or not value.lower().startswith('/subscriptions/'+self.subscription+'/'):
            raise ValueError('resource outside subscription')
        if not re.fullmatch(r'/[A-Za-z0-9_./-]+',value) or '..' in value.split('/') or kind.lower() not in value.lower().split('/'):
            raise ValueError('invalid Azure resource ID')
        return value

    def spec(self,cmd,offer,token):
        nic=self._resource(offer['nic_id'],'networkInterfaces')
        image=self._resource(offer['image_id'],'images')
        name=self.name(token)
        ssh=offer['ssh_public_key']
        if not isinstance(ssh,str) or not ssh.startswith(('ssh-ed25519 ','ssh-rsa ')) or '\n' in ssh:
            raise ValueError('approved public SSH key required')
        user=part(offer['admin_user'])
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}',user):
            raise ValueError('invalid admin username')
        properties=dict(hardwareProfile={'vmSize':part(offer['vm_size'])},
            storageProfile={'imageReference':{'id':image},
                            'osDisk':{'createOption':'FromImage','deleteOption':'Delete'}},
            osProfile={'computerName':name[:63],'adminUsername':user,
                       'linuxConfiguration':{'disablePasswordAuthentication':True,
                           'ssh':{'publicKeys':[{'path':'/home/'+user+'/.ssh/authorized_keys','keyData':ssh}]}}},
            networkProfile={'networkInterfaces':[{'id':nic,'properties':{'primary':True,'deleteOption':'Detach'}}]})
        if offer['spot']:
            cap=offer['spot_max_price']
            if type(cap) not in (int,float) or not 0<cap<100000:
                raise ValueError('explicit positive spot price ceiling required')
            properties.update(priority='Spot',evictionPolicy='Delete',billingProfile={'maxPrice':cap})
        return dict(location=self.location,tags={'gryvia-command':token,'gryvia-managed':'true'},properties=properties)

    def preflight(self,spec):
        nic=spec['properties']['networkProfile']['networkInterfaces'][0]['id']
        _,obj=self.rest.request('GET',nic+'?api-version=2024-05-01')
        if obj['id'].lower()!=nic.lower() or obj['location'].lower()!=self.location.lower():
            raise AdapterError('Azure NIC identity mismatch')
        props=obj['properties']
        if props.get('virtualMachine') or not props.get('ipConfigurations'):
            raise AdapterError('NIC must be dedicated and unattached')
        if any(x['properties'].get('publicIPAddress') for x in props['ipConfigurations']):
            raise AdapterError('public IP not allowed')

    def create(self,name,spec,token):
        # Conditional PUT explicitly forbids updating a preexisting VM.
        return self.rest.request('PUT',self.path(name),spec,headers={'If-None-Match':'*'})

    def get(self,name):
        return self.rest.request('GET',self.path(name),missing=True)[1]

    def inspect(self,name,obj,spec,token):
        props=obj['properties']
        expected=spec['properties']
        tags=obj.get('tags',{})
        if (obj['id'].lower()!=(self.vm_base+name).lower() or obj['location'].lower()!=self.location.lower()
                or tags.get('gryvia-command')!=token or tags.get('gryvia-managed')!='true'
                or props['hardwareProfile']['vmSize']!=expected['hardwareProfile']['vmSize']
                or (props.get('priority')=='Spot')!=('priority' in expected)):
            raise AdapterError('Azure VM ownership or shape mismatch')
        nics=props['networkProfile']['networkInterfaces']
        if len(nics)!=1 or nics[0]['id'].lower()!=expected['networkProfile']['networkInterfaces'][0]['id'].lower():
            raise AdapterError('Azure NIC mismatch')
        if props['storageProfile']['imageReference']['id'].lower()!=expected['storageProfile']['imageReference']['id'].lower():
            raise AdapterError('Azure image mismatch')
        uid=uuidstr(props['vmId'])
        state=props.get('provisioningState')
        if state=='Failed':
            return uid,'unready'
        if state!='Succeeded':
            return uid,'pending'
        _,view=self.rest.request('GET',self.vm_base+part(name)+'/instanceView?api-version='+self.version)
        statuses={s['code'] for s in view.get('statuses',[])}
        if 'PowerState/running' in statuses:
            return uid,'running'
        if statuses & {'PowerState/stopped','PowerState/deallocated','PowerState/deallocating','PowerState/stopping'}:
            return uid,'unready'
        return uid,'pending'

    def delete(self,name,obj,token):
        return self.rest.request('DELETE',self.path(name),missing=True)[0] in (200,202,204)


class GCP:
    provider='gcp'

    def __init__(self,config,rest):
        self.config,self.rest=config,rest
        self.project=part(config['project'])
        self.zone=part(config['zone'])
        self.scope=self.project+'/'+self.zone
        self.base='/compute/v1/projects/'+self.project+'/zones/'+self.zone
        self.instances=self.base+'/instances'
        self.region=self.zone.rsplit('-',1)[0]

    def name(self,token):
        return 'gryvia-'+token[:48]

    @staticmethod
    def _ref(value,pattern):
        if not isinstance(value,str) or not re.fullmatch(pattern,value):
            raise ValueError('invalid GCP resource reference')
        return value

    def spec(self,cmd,offer,token):
        machine=part(offer['machine_type'])
        # This first adapter deliberately supports attachable accelerators
        # on N1, not integrated GPU machine families with different semantics.
        if not machine.startswith('n1-'):
            raise ValueError('only N1 attachable-GPU machine types supported')
        accelerator=part(offer['accelerator_type'])
        image=self._ref(offer['image'],r'projects/[a-z0-9-]+/global/images/[a-z0-9-]+')
        subnet=self._ref(offer['subnetwork'],r'projects/[a-z0-9-]+/regions/[a-z0-9-]+/subnetworks/[a-z0-9-]+')
        if subnet.split('/')[3]!=self.region:
            raise ValueError('subnet region mismatch')
        scheduling={'onHostMaintenance':'TERMINATE','automaticRestart':False}
        if offer['spot']:
            scheduling.update(provisioningModel='SPOT',instanceTerminationAction='DELETE')
        return dict(name=self.name(token),machineType='zones/'+self.zone+'/machineTypes/'+machine,
                    labels={'gryvia-command-a':token[:32],'gryvia-command-b':token[32:],'gryvia-managed':'true'},
                    disks=[{'boot':True,'autoDelete':True,'initializeParams':{'sourceImage':image}}],
                    networkInterfaces=[{'subnetwork':subnet}],serviceAccounts=[],scheduling=scheduling,
                    guestAccelerators=[{'acceleratorType':'zones/'+self.zone+'/acceleratorTypes/'+accelerator,
                                        'acceleratorCount':cmd['count']}])

    def preflight(self,spec):
        _,obj=self.rest.request('GET',self.base+'/acceleratorTypes/'+part(spec['guestAccelerators'][0]['acceleratorType'].split('/')[-1]))
        if obj.get('maximumCardsPerInstance',0)<spec['guestAccelerators'][0]['acceleratorCount']:
            raise AdapterError('accelerator count exceeds provider shape')

    def create(self,name,spec,token):
        request_id=str(uuid.uuid5(uuid.NAMESPACE_URL,token))
        return self.rest.request('POST',self.instances+'?'+urlencode({'requestId':request_id}),spec)

    def get(self,name):
        return self.rest.request('GET',self.instances+'/'+part(name),missing=True)[1]

    @staticmethod
    def _suffix(actual,expected):
        return isinstance(actual,str) and (actual==expected or actual.endswith('/'+expected))

    def inspect(self,name,obj,spec,token):
        if (obj.get('name')!=name or not self._suffix(obj.get('zone'),'zones/'+self.zone)
                or not self._suffix(obj.get('machineType'),spec['machineType'])
                or any(obj.get('labels',{}).get(k)!=v for k,v in spec['labels'].items())
                or (obj.get('scheduling',{}).get('provisioningModel')=='SPOT')!=
                    (spec['scheduling'].get('provisioningModel')=='SPOT')):
            raise AdapterError('GCP instance ownership or shape mismatch')
        links=obj.get('networkInterfaces',[])
        if len(links)!=1 or not self._suffix(links[0].get('subnetwork'),spec['networkInterfaces'][0]['subnetwork']) or links[0].get('accessConfigs'):
            raise AdapterError('GCP network identity mismatch')
        accelerators=obj.get('guestAccelerators',[])
        want=spec['guestAccelerators'][0]
        if len(accelerators)!=1 or accelerators[0]['acceleratorCount']!=want['acceleratorCount'] or not self._suffix(accelerators[0]['acceleratorType'],want['acceleratorType']):
            raise AdapterError('GCP GPU shape mismatch')
        uid=str(obj['id'])
        if not uid.isdigit():
            raise AdapterError('invalid GCP resource UID')
        state=obj.get('status')
        return uid,'running' if state=='RUNNING' else 'unready' if state in ('STOPPING','SUSPENDING','SUSPENDED','TERMINATED') else 'pending'

    def delete(self,name,obj,token):
        request_id=str(uuid.uuid5(uuid.NAMESPACE_URL,token+'delete'))
        status,operation=self.rest.request('DELETE',self.instances+'/'+part(name)+'?'+urlencode({'requestId':request_id}),missing=True)
        return status in (200,202,204) and not (operation or {}).get('error')


class CloudAdapter:
    def __init__(self,store,provider,config,probe,clock=None):
        self.store,self.provider,self.config,self.probe=store,provider,config,probe
        self.clock=clock or (lambda:int(time.time()))
        self.region=label(config['region'])
        self.cluster=label(config['cluster'])
        with store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS cloud_launch(
                token TEXT PRIMARY KEY,provider TEXT NOT NULL,scope TEXT NOT NULL,spec TEXT NOT NULL,
                attempted INTEGER NOT NULL,uid TEXT,delete_accepted INTEGER NOT NULL DEFAULT 0,
                absent_at INTEGER)''')

    def row(self,token):
        with self.store.tx() as c:
            r=c.execute('SELECT * FROM cloud_launch WHERE token=?',(token,)).fetchone()
            return dict(r) if r else None

    def claim(self,token,spec,attempted):
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM cloud_launch WHERE token=?',(token,)).fetchone()
            if old:
                self.check(old,spec)
                return False
            c.execute('INSERT INTO cloud_launch VALUES (?,?,?,?,?,NULL,0,NULL)',
                      (token,self.provider.provider,self.provider.scope,canonical(spec),attempted))
            return True

    def check(self,row,spec):
        if (row['provider'],row['scope'],row['spec'])!=(self.provider.provider,self.provider.scope,canonical(spec)):
            raise AdapterError('immutable cloud mapping changed')

    def record(self,token,uid):
        with self.store.tx() as c:
            row=c.execute('SELECT * FROM cloud_launch WHERE token=?',(token,)).fetchone()
            if not row or not row['attempted'] or row['uid'] not in (None,uid):
                raise AdapterError('resource UID conflict')
            c.execute('UPDATE cloud_launch SET uid=?,absent_at=NULL WHERE token=?',(uid,token))

    def identity(self,token,uid):
        return self.provider.provider+'-'+hashlib.sha256(canonical([self.provider.scope,token,uid]).encode()).hexdigest()

    def reconcile(self,cmd):
        action=cmd['action']
        if action not in ('provision','checkpoint-and-drain','terminate') or cmd['command_id']!=cid(cmd,action):
            raise AdapterError('command identity mismatch')
        if cmd['provider']!=self.provider.provider or cmd['region']!=self.region or cmd['resource']!='nvidia.com/gpu':
            raise AdapterError('provider scope mismatch')
        offer=self.config['offers'][cmd['offer']]
        integer(offer['count'],1,128); integer(offer['memory']); integer(offer['max_rate'],0)
        if type(offer['spot']) is not bool:
            raise ValueError('invalid spot policy')
        if (cmd['sku']!=offer['sku'] or cmd['count']!=offer['count'] or cmd['memory']!=offer['memory']
                or cmd['spot']!=int(offer['spot']) or cmd['rate']>offer['max_rate']):
            raise AdapterError('offer mapping mismatch')
        token=cid(cmd,'provision')
        name=self.provider.name(token)
        spec=self.provider.spec(cmd,offer,token)
        envelope=dict(spec=spec,offer=offer,region=self.region,cluster=self.cluster)
        row=self.row(token)
        if row:
            self.check(row,envelope)
        obj=self.provider.get(name)
        result={'command_id':cmd['command_id'],'status':'pending'}
        if obj is None:
            if action=='provision':
                if row:
                    if not row['attempted']:
                        result.update(status='absent',confirmed_no_allocation=True)
                    return result
                allowed=cmd['allow_create'] is True and self.clock()<=cmd['create_by']
                if allowed:
                    self.provider.preflight(spec)
                    if self.clock()<=cmd['create_by'] and self.claim(token,envelope,1):
                        if self.clock()<=cmd['create_by']:
                            self.provider.create(name,spec,token)
                else:
                    self.claim(token,envelope,0)
                    if not self.row(token)['attempted']:
                        result.update(status='absent',confirmed_no_allocation=True)
                return result
            if not row or not row['uid'] or cmd['instance']!=self.identity(token,row['uid']):
                raise AdapterError('unknown cloud allocation')
            if action=='terminate' and row['delete_accepted']:
                # Confirm absence twice after an accepted delete. Unknown
                # create or delete outcomes never imply absence.
                now=self.clock()
                with self.store.tx() as c:
                    current=c.execute('SELECT * FROM cloud_launch WHERE token=?',(token,)).fetchone()
                    if current['absent_at'] is None:
                        c.execute('UPDATE cloud_launch SET absent_at=? WHERE token=?',(now,token))
                    elif now-current['absent_at']>=10:
                        result.update(status='absent',instance=cmd['instance'],confirmed_absent=True)
            return result
        if not row:
            row=self.row(token)
            if not row:
                raise AdapterError('untracked cloud resource')
        self.check(row,envelope)
        uid,state=self.provider.inspect(name,obj,spec,token)
        self.record(token,uid)
        identity=self.identity(token,uid)
        if action!='provision' and cmd['instance']!=identity:
            raise AdapterError('cloud instance identity mismatch')
        if action=='terminate':
            if self.provider.delete(name,obj,token):
                with self.store.tx() as c:
                    c.execute('UPDATE cloud_launch SET delete_accepted=1 WHERE token=?',(token,))
            return result
        if action=='provision' and state=='unready':
            return dict(result,status='allocated-unready',instance=identity)
        if action=='provision' and state!='running':
            return result
        probe=self.probe.reconcile(dict(cmd,instance=identity,cloud_resource=name,cloud_uid=uid,
                                        cloud_scope=self.provider.scope,expected_cluster=self.cluster,
                                        expected_pool=identity,probe_action='inventory' if action=='provision' else 'drain'))
        if probe.get('command_id')!=cmd['command_id'] or probe.get('instance')!=identity:
            raise AdapterError('probe identity mismatch')
        if action=='checkpoint-and-drain':
            if probe.get('status')=='drained' and probe.get('confirmed_no_workloads') is True:
                result.update(status='drained',instance=identity,confirmed_no_workloads=True)
            return result
        if probe.get('status')=='allocated-unready':
            return dict(result,status='allocated-unready',instance=identity)
        if probe.get('status')=='pending':
            return result
        if probe.get('status')!='ready' or probe.get('cluster')!=self.cluster or probe.get('pool')!=identity:
            raise AdapterError('probe placement mismatch')
        for key in ('provider','region','resource','sku','count','memory'):
            if type(probe.get(key)) is not type(cmd[key]) or probe[key]!=cmd[key]:
                raise AdapterError('probe shape mismatch')
        datasets=probe.get('datasets')
        if (probe.get('exclusive') is not True or not isinstance(datasets,list)
                or not all(isinstance(x,str) for x in datasets) or not set(cmd['offer_datasets']).issubset(datasets)):
            raise AdapterError('independent inventory not verified')
        now=self.clock()
        integer(probe['observed'],max(0,now-30),now)
        return {**result,**{k:probe[k] for k in ('status','instance','cluster','pool','observed','datasets','exclusive',
                                                'provider','region','resource','sku','count','memory')},
                **{k:probe[k] for k in ('node','node_uid','provider_id') if k in probe}}

    def scan(self,bursting):
        """Refresh ready pools without initiating new cloud allocation."""
        result={'refreshed':0,'draining':0,'unknown':0}
        with bursting.store.tx() as c:
            rows=c.execute("""SELECT b.*,o.provider,o.region,o.resource,o.sku,o.memory,o.rate,o.spot,
                o.datasets AS offer_datasets FROM burst_intent b JOIN burst_offer o ON o.id=b.offer
                WHERE b.state='ready' AND o.provider=? AND o.region=? ORDER BY b.tenant,b.id""",
                (self.provider.provider,self.region)).fetchall()
            commands=[]
            for row in rows:
                if row['offer'] not in self.config['offers']:
                    continue
                cmd=bursting._result(row)
                cmd.update(action='provision',allow_create=False,create_by=0,
                           offer_datasets=json.loads(row['offer_datasets']))
                cmd['command_id']=cid(cmd,'provision')
                commands.append(cmd)
        for cmd in commands:
            try:
                row=self.row(cmd['command_id'])
                if (not row or not row['uid'] or not row['attempted']
                        or self.identity(cmd['command_id'],row['uid'])!=cmd['instance']
                        or cmd['cluster']!=self.cluster or cmd['pool']!=cmd['instance']):
                    raise AdapterError('untracked ready pool')
                receipt=self.reconcile(cmd)
                if receipt.get('instance')!=cmd['instance']:
                    result['unknown']+=1
                    continue
                if receipt['status']=='ready':
                    bursting.verify_node_identity(cmd['cluster'],cmd['pool'],receipt)
                    bursting.federation.observe(cmd['cluster'],cmd['pool'],cmd['region'],cmd['provider'],
                        cmd['resource'],cmd['sku'],cmd['count'],cmd['memory'],cmd['rate'],
                        receipt['observed'],True,cmd['offer_datasets'],self.clock())
                    result['refreshed']+=1
                elif receipt['status']=='allocated-unready':
                    bursting.drain(cmd['tenant'],cmd['id'],now=self.clock())
                    result['draining']+=1
                else:
                    result['unknown']+=1
            except Exception:
                result['unknown']+=1
        return result


def select_route(routes,cmd):
    matches=[r for r in routes if r['provider']==cmd['provider'] and r['region']==cmd['region']
             and cmd['offer'] in r['offers']]
    if len(matches)!=1:
        raise AdapterError('missing or ambiguous cloud route')
    return matches[0]


def build_adapter(store,config):
    if config['provider']=='azure':
        from azure.identity import DefaultAzureCredential
        credential=DefaultAzureCredential()
        rest=Rest('https://management.azure.com',lambda:credential.get_token('https://management.azure.com/.default').token)
        provider=Azure(config,rest)
    elif config['provider']=='gcp':
        import google.auth
        from google.auth.transport.requests import Request as AuthRequest
        credentials,_=google.auth.default(scopes=['https://www.googleapis.com/auth/compute'])
        def access():
            if not credentials.valid:
                credentials.refresh(AuthRequest())
            return credentials.token
        provider=GCP(config,Rest('https://compute.googleapis.com',access))
    else:
        raise ValueError('unsupported cloud provider')
    return CloudAdapter(store,provider,config,ExecutableAdapter(config['probe_argv'],timeout=20))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True)
    parser.add_argument('--journal',required=True)
    parser.add_argument('--scan',action='store_true')
    parser.add_argument('--capacity-db')
    args=parser.parse_args()
    try:
        routes=json.loads(Path(args.config).read_text())['routes']
        store=Capacity(Path(args.journal))
        if args.scan:
            if not args.capacity_db:
                raise ValueError('capacity database required')
            seen=set()
            for r in routes:
                for offer in r['offers']:
                    key=(r['provider'],r['region'],offer)
                    if key in seen:
                        raise AdapterError('ambiguous inventory route')
                    seen.add(key)
            bursting=Bursting(Capacity(Path(args.capacity_db)))
            result=[dict(provider=r['provider'],region=r['region'],**build_adapter(store,r).scan(bursting))
                    for r in routes]
        else:
            cmd=json.loads(sys.stdin.read(65537))
            config=select_route(routes,cmd)
            result=build_adapter(store,config).reconcile(cmd)
        print(json.dumps(result))
    except Exception:
        print('cloud reconciliation failed; inspect protected provider logs',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

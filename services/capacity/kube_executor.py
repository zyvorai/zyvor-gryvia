"""Opt-in Kubernetes Job execution for reservation-backed bindings.

A local worker uses explicit trusted cluster configurations and one durable
create attempt per binding. Unknown outcomes are reconciled by name, never by
blind creation retries. No live cluster is required for the unit tests.
"""
import argparse
import json
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import (Request, build_opener, HTTPSHandler, ProxyHandler,
                            HTTPRedirectHandler)

from capacity import Capacity, integer
from federated import MAX_TIME, label
from runtime import DNS
from workload_binding import WorkloadBinding


class KubeError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class KubeClient:
    """Minimal TLS-verified Kubernetes REST adapter, no kubeconfig exec plugins."""
    def __init__(self, server, ca_file, token_file, namespaces, timeout=10):
        parsed=urlsplit(server)
        if (parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ('','/') or parsed.query or parsed.fragment):
            raise ValueError('explicit HTTPS API origin required')
        if not isinstance(namespaces,list) or not namespaces or not all(
                isinstance(n,str) and DNS.fullmatch(n) for n in namespaces):
            raise ValueError('namespace allowlist required')
        self.server=server.rstrip('/')
        self.namespaces=set(namespaces)
        self.token_file=Path(token_file)
        self.timeout=integer(timeout,1,60)
        context=ssl.create_default_context(cafile=ca_file)
        self.opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=context))

    def _path(self,namespace,kind,name=None):
        if namespace not in self.namespaces:
            raise KubeError('namespace not allowed')
        if name is not None and (not isinstance(name,str) or not DNS.fullmatch(name)):
            raise KubeError('invalid Job name')
        if kind=='jobs':
            path='/apis/batch/v1/namespaces/'+quote(namespace,safe='')+'/jobs'
        elif kind=='pods':
            path='/api/v1/namespaces/'+quote(namespace,safe='')+'/pods'
        else:
            raise KubeError('invalid resource')
        return path+('/'+quote(name,safe='') if name is not None else '')

    def _request(self,method,path,body=None,not_found=False,content_type='application/json'):
        try:
            token=self.token_file.read_text().strip()
            if not token or any(c.isspace() for c in token):
                raise KubeError('invalid token file')
            data=json.dumps(body).encode() if body is not None else None
            req=Request(self.server+path,data=data,method=method,
                        headers={'Authorization':'Bearer '+token,'Content-Type':content_type,
                                 'Accept':'application/json'})
            with self.opener.open(req,timeout=self.timeout) as response:
                raw=response.read(4*1024*1024+1)
            if len(raw)>4*1024*1024:
                raise KubeError('oversized API response')
            result=json.loads(raw)
            if not isinstance(result,dict):
                raise KubeError('invalid API response')
            return result
        except HTTPError as exc:
            if exc.code==404 and not_found:
                return None
            raise KubeError('Kubernetes HTTP '+str(exc.code)) from None
        except (OSError,URLError,ValueError,UnicodeError) as exc:
            raise KubeError('Kubernetes request failed') from None

    def get_node(self,name):
        from runtime import NODE
        if not isinstance(name,str) or not NODE.fullmatch(name):
            raise KubeError('invalid node name')
        return self._request('GET','/api/v1/nodes/'+quote(name,safe=''),not_found=True)

    def get_pvc(self,namespace,name):
        if namespace not in self.namespaces or not isinstance(name,str) or not DNS.fullmatch(name):
            raise KubeError('invalid PVC identity')
        return self._request('GET','/api/v1/namespaces/'+quote(namespace,safe='')+
                             '/persistentvolumeclaims/'+quote(name,safe=''),not_found=True)

    def get(self,namespace,name):
        return self._request('GET',self._path(namespace,'jobs',name),not_found=True)

    def create(self,namespace,manifest):
        return self._request('POST',self._path(namespace,'jobs'),manifest)

    def delete(self,namespace,name,uid):
        return self._request('DELETE',self._path(namespace,'jobs',name),
                             {'apiVersion':'v1','kind':'DeleteOptions','propagationPolicy':'Foreground',
                              'preconditions':{'uid':uid}},not_found=True)

    def no_active_pods(self,namespace,uid):
        # Scan namespace pages by owner UID, not only mutable labels.
        path=self._path(namespace,'pods')
        cursor=''
        seen=set()
        for _ in range(100):
            query={'limit':200}
            if cursor:
                query['continue']=cursor
            page=self._request('GET',path+'?'+urlencode(query))
            if not isinstance(page.get('items'),list):
                raise KubeError('invalid Pod list')
            for pod in page['items']:
                owner=pod.get('metadata',{}).get('ownerReferences',[])
                if any(x.get('uid')==uid and x.get('kind')=='Job' for x in owner):
                    if pod.get('status',{}).get('phase') not in ('Succeeded','Failed'):
                        return False
            cursor=page.get('metadata',{}).get('continue','')
            if not cursor:
                return True
            if cursor in seen:
                raise KubeError('invalid pagination')
            seen.add(cursor)
        raise KubeError('Pod list exceeds reconciliation bound')


def verify_job(job,manifest,expected_uid=None):
    """Check identity and execution-critical fields, tolerating API defaults."""
    try:
        meta,expected=job['metadata'],manifest['metadata']
        uid=label(meta['uid'])
        if (job.get('kind')!='Job' or job.get('apiVersion')!='batch/v1'
                or meta['name']!=expected['name'] or meta['namespace']!=expected['namespace']
                or (expected_uid is not None and uid!=expected_uid)
                or any(meta.get('annotations',{}).get(k)!=v for k,v in expected['annotations'].items())):
            raise KubeError('Job identity mismatch')
        spec,desired=job['spec'],manifest['spec']
        for field in ('activeDeadlineSeconds','backoffLimit'):
            if spec.get(field)!=desired[field]:
                raise KubeError('Job execution settings mismatch')
        if spec.get('parallelism',1)!=1 or spec.get('completions',1)!=1:
            raise KubeError('Job multiplicity mismatch')
        template=spec['template']
        want_template=desired['template']
        if any(template.get('metadata',{}).get('annotations',{}).get(k)!=v
               for k,v in want_template['metadata']['annotations'].items()):
            raise KubeError('Pod binding mismatch')
        pod,want=template['spec'],want_template['spec']
        for field in ('nodeSelector','restartPolicy','automountServiceAccountToken','securityContext'):
            if pod.get(field)!=want[field]:
                raise KubeError('Pod execution settings mismatch')
        if (pod.get('initContainers') or pod.get('ephemeralContainers')
                or pod.get('hostNetwork') or pod.get('hostPID') or pod.get('hostIPC')
                or pod.get('nodeName') or pod.get('serviceAccountName','default')!='default'):
            raise KubeError('unexpected Pod privileges or placement')
        def volumes(items):
            normalized=[]
            for v in items:
                v=dict(v)
                if 'persistentVolumeClaim' in v:
                    v['persistentVolumeClaim']=dict(v['persistentVolumeClaim'])
                    v['persistentVolumeClaim'].setdefault('readOnly',False)
                normalized.append(v)
            return normalized
        if volumes(pod.get('volumes',[]))!=volumes(want.get('volumes',[])):
            raise KubeError('unexpected checkpoint volume')
        for tolerance in want.get('tolerations',[]):
            if tolerance not in pod.get('tolerations',[]):
                raise KubeError('dedicated tenant toleration missing')
        if len(pod['containers'])!=1:
            raise KubeError('unexpected containers')
        actual,expected=pod['containers'][0],want['containers'][0]
        for field in ('name','image','command','resources','securityContext'):
            if actual.get(field)!=expected[field]:
                raise KubeError('container execution settings mismatch')
        def mounts(items):
            return [dict({'readOnly':False},**x) for x in items]
        if (actual.get('env',[])!=expected.get('env',[]) or
                mounts(actual.get('volumeMounts',[]))!=mounts(expected.get('volumeMounts',[]))):
            raise KubeError('checkpoint mount or environment mismatch')
        if any(actual.get(field) for field in ('args','envFrom','volumeDevices','lifecycle')):
            raise KubeError('unexpected container configuration')
        return uid
    except (KeyError,TypeError,ValueError,AttributeError):
        raise KubeError('invalid Job object') from None


class Executor:
    def __init__(self,store,clients,clock=None):
        self.store=store
        self.binding=WorkloadBinding(store)
        self.clients=dict(clients)
        self.clock=clock or (lambda:int(time.time()))
        with store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS workload_execution(
                tenant TEXT NOT NULL,hold TEXT NOT NULL,manifest TEXT,
                outcome TEXT NOT NULL,updated INTEGER NOT NULL,
                PRIMARY KEY(tenant,hold),FOREIGN KEY(tenant,hold)
                REFERENCES workload_binding(tenant,hold))''')

    def enroll(self,tenant,hold):
        tenant,hold=label(tenant),label(hold)
        with self.store.tx() as c:
            row=c.execute('SELECT state FROM workload_binding WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
            if not row or row['state']!='prepared':
                raise ValueError('prepared binding required')
            c.execute('INSERT OR IGNORE INTO workload_execution VALUES (?,?,NULL,?,?)',
                      (tenant,hold,'enrolled',self.clock()))

    def _rows(self):
        with self.store.tx() as c:
            return [dict(r) for r in c.execute("""SELECT e.*,b.cluster,b.namespace,b.name,b.image,b.command,
                b.fingerprint,b.state,b.uid FROM workload_execution e JOIN workload_binding b
                ON b.tenant=e.tenant AND b.hold=e.hold WHERE b.state!='finished'
                ORDER BY e.updated,e.tenant,e.hold""").fetchall()]

    def status(self):
        with self.store.tx() as c:
            return [dict(r) for r in c.execute('''SELECT e.tenant,e.hold,b.cluster,b.namespace,b.name,
                b.state,b.uid,e.outcome,e.updated FROM workload_execution e JOIN workload_binding b
                ON b.tenant=e.tenant AND b.hold=e.hold ORDER BY e.tenant,e.hold''')]

    def _outcome(self,row,value):
        with self.store.tx() as c:
            c.execute('UPDATE workload_execution SET outcome=?,updated=? WHERE tenant=? AND hold=?',
                      (value,self.clock(),row['tenant'],row['hold']))

    def _check_node(self,row,client):
        with self.store.tx() as c:
            mapping=c.execute('''SELECT n.node,i.node_uid,i.provider_id FROM federation_hold h
                JOIN workload_node n ON n.cluster=h.cluster AND n.pool=h.pool
                JOIN workload_node_identity i ON i.cluster=n.cluster AND i.pool=n.pool
                WHERE h.tenant=? AND h.id=?''',(row['tenant'],row['hold'])).fetchone()
        if mapping:
            node=client.get_node(mapping['node'])
            if (not node or node.get('metadata',{}).get('uid')!=mapping['node_uid']
                    or node.get('spec',{}).get('providerID')!=mapping['provider_id']
                    or node.get('spec',{}).get('unschedulable')
                    or node.get('metadata',{}).get('deletionTimestamp')
                    or not any(c.get('type')=='Ready' and c.get('status')=='True' for c in node.get('status',{}).get('conditions',[]))
                    or not any(t.get('key')=='gryvia.io/dedicated' and t.get('value')==row['tenant']
                               and t.get('effect')=='NoSchedule' for t in node.get('spec',{}).get('taints',[]))):
                raise KubeError('live node identity or scheduling state mismatch')

    def _check_checkpoint(self,row,client,manifest):
        annotations=manifest['metadata']['annotations']
        expected=annotations.get('gryvia.io/checkpoint-pvc-uid')
        if expected is not None:
            claim=manifest['spec']['template']['spec']['volumes'][0]['persistentVolumeClaim']['claimName']
            pvc=client.get_pvc(row['namespace'],claim)
            if (not pvc or pvc.get('metadata',{}).get('uid')!=expected
                    or pvc.get('metadata',{}).get('name')!=claim
                    or pvc.get('metadata',{}).get('namespace')!=row['namespace']
                    or pvc.get('metadata',{}).get('deletionTimestamp')
                    or pvc.get('status',{}).get('phase')!='Bound'):
                raise KubeError('checkpoint PVC identity or bound state mismatch')

    def _claim(self,row,manifest):
        with self.store.tx() as c:
            # Recheck active reservation and fencing immediately before the
            # durable one-shot create claim. Network calls stay outside SQLite.
            self.binding._admission(c,row['tenant'],row['hold'],self.clock())
            current=c.execute('SELECT state FROM workload_binding WHERE tenant=? AND hold=?',
                              (row['tenant'],row['hold'])).fetchone()
            if current['state']!='prepared':
                return False
            return c.execute('''UPDATE workload_execution SET manifest=?,outcome='create-attempted',updated=?
                WHERE tenant=? AND hold=? AND manifest IS NULL''',
                (json.dumps(manifest),self.clock(),row['tenant'],row['hold'])).rowcount==1

    def _stop_required(self,row):
        now=self.clock()
        with self.store.tx() as c:
            h=c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(row['tenant'],row['hold'])).fetchone()
            if h['state']!='held' or now>=h['end'] or now<h['start']:
                return True
            p=c.execute('SELECT ready FROM federation_pool WHERE cluster=? AND pool=?',(h['cluster'],h['pool'])).fetchone()
            f=self.binding.federation.blocked(c,h['cluster'],h['pool'])
            return not p or not p['ready'] or bool(f)

    def _reconcile(self,row):
        client=self.clients.get(row['cluster'])
        if client is None:
            return 'unconfigured'
        tenant,hold,namespace,name=(row[k] for k in ('tenant','hold','namespace','name'))
        job=client.get(namespace,name)
        manifest=json.loads(row['manifest']) if row['manifest'] else None
        if manifest is None:
            if job is not None or row['uid'] is not None or row['state']!='prepared':
                return 'identity-conflict'
            prepared=self.binding.prepare(tenant,hold,image=row['image'],command=json.loads(row['command']),now=self.clock())
            manifest=prepared['manifest']
            self._check_node(row,client)
            self._check_checkpoint(row,client,manifest)
            if not self._claim(row,manifest):
                return 'claim-skipped'
            # Never issue a second POST after an ambiguous result or crash.
            if self._stop_required(row):
                return 'create-blocked'
            job=client.create(namespace,manifest)
        if job is None:
            if row['uid'] and client.no_active_pods(namespace,row['uid']):
                self.binding.finished(tenant,hold,uid=row['uid'],confirmed_no_workloads=True)
                return 'finished'
            return 'awaiting-identity'
        uid=verify_job(job,manifest,row['uid'])
        self.binding.submitted(tenant,hold,uid=uid,fingerprint=row['fingerprint'])
        if self._stop_required(row):
            client.delete(namespace,name,uid)
            return 'stopping'
        terminal=any(x.get('type') in ('Complete','Failed') and x.get('status')=='True'
                     for x in job.get('status',{}).get('conditions',[]))
        if terminal and client.no_active_pods(namespace,uid):
            self.binding.finished(tenant,hold,uid=uid,confirmed_no_workloads=True)
            return 'finished'
        return 'running'

    def tick(self,limit=100):
        integer(limit,1,1000)
        result={}
        for row in self._rows()[:limit]:
            try:
                outcome=self._reconcile(row)
            except (KubeError,ValueError,KeyError,TypeError,AttributeError):
                outcome='retry'
            self._outcome(row,outcome)
            result[outcome]=result.get(outcome,0)+1
        return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',required=True)
    sub=parser.add_subparsers(dest='action',required=True)
    enroll=sub.add_parser('enroll')
    enroll.add_argument('tenant'); enroll.add_argument('hold')
    sub.add_parser('status')
    run=sub.add_parser('run')
    run.add_argument('--config',required=True)
    run.add_argument('--interval',type=int,default=5)
    run.add_argument('--once',action='store_true')
    args=parser.parse_args()
    store=Capacity(Path(args.db))
    if args.action=='enroll':
        Executor(store,{}).enroll(args.tenant,args.hold)
        return
    if args.action=='status':
        print(json.dumps(Executor(store,{}).status()))
        return
    config=json.loads(Path(args.config).read_text())
    clients={label(k):KubeClient(**v) for k,v in config.items()}
    executor=Executor(store,clients)
    interval=integer(args.interval,1,300)
    while True:
        print(json.dumps(executor.tick()),flush=True)
        if args.once:
            return
        time.sleep(interval)


if __name__=='__main__':
    main()

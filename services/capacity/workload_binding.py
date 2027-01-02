"""Single-node, reservation-backed Kubernetes Job preparation.

This is an admin-only bridge, not a Kubernetes client or admission webhook.
A trusted dispatcher must hold exclusive scheduler authority, enforce the
absolute deadline, and reconcile deterministic Job identities before apply.
"""
import hashlib
import json

from capacity import integer
from federated import FederatedCapacity, MAX_TIME, label, peak
from runtime import DNS, NODE, render_job


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class WorkloadBinding:
    def __init__(self, store):
        self.store = store
        self.federation = FederatedCapacity(store)
        with store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS workload_node(
                cluster TEXT NOT NULL,pool TEXT NOT NULL,node TEXT NOT NULL,
                PRIMARY KEY(cluster,pool),UNIQUE(cluster,node),
                FOREIGN KEY(cluster,pool) REFERENCES federation_pool(cluster,pool))''')
            c.execute('''CREATE TABLE IF NOT EXISTS workload_namespace(
                tenant TEXT NOT NULL,cluster TEXT NOT NULL,namespace TEXT NOT NULL,
                PRIMARY KEY(tenant,cluster),UNIQUE(cluster,namespace),
                FOREIGN KEY(tenant) REFERENCES federation_policy(tenant))''')
            c.execute('''CREATE TABLE IF NOT EXISTS workload_binding(
                tenant TEXT NOT NULL,hold TEXT NOT NULL,cluster TEXT NOT NULL,
                namespace TEXT NOT NULL,name TEXT NOT NULL,fingerprint TEXT NOT NULL,
                image TEXT NOT NULL,command TEXT NOT NULL,created INTEGER NOT NULL,
                state TEXT NOT NULL,uid TEXT,
                PRIMARY KEY(tenant,hold),UNIQUE(cluster,namespace,name),
                FOREIGN KEY(tenant,hold) REFERENCES federation_hold(tenant,id))''')

            c.execute("""CREATE TABLE IF NOT EXISTS recovery_execution(
                tenant TEXT NOT NULL,hold TEXT NOT NULL,source TEXT NOT NULL,manifest TEXT NOT NULL,
                config TEXT NOT NULL,root TEXT NOT NULL UNIQUE,store_id TEXT NOT NULL UNIQUE,
                attempt TEXT NOT NULL,generation INTEGER NOT NULL,state TEXT NOT NULL,
                updated INTEGER NOT NULL,PRIMARY KEY(tenant,hold),
                FOREIGN KEY(tenant,hold) REFERENCES federation_hold(tenant,id))""")

    def namespace(self, tenant, cluster, namespace):
        tenant, cluster = label(tenant), label(cluster)
        if not isinstance(namespace,str) or not DNS.fullmatch(namespace):
            raise ValueError('invalid namespace')
        with self.store.tx() as c:
            old = c.execute('SELECT namespace FROM workload_namespace WHERE tenant=? AND cluster=?',
                            (tenant,cluster)).fetchone()
            if old:
                if old['namespace'] != namespace:
                    raise ValueError('namespace mapping immutable')
                return
            c.execute('INSERT INTO workload_namespace VALUES (?,?,?)',(tenant,cluster,namespace))

    def node(self, cluster, pool, node):
        cluster,pool = label(cluster),label(pool)
        if not isinstance(node,str) or not NODE.fullmatch(node):
            raise ValueError('invalid node')
        with self.store.tx() as c:
            old = c.execute('SELECT node FROM workload_node WHERE cluster=? AND pool=?',
                            (cluster,pool)).fetchone()
            if old:
                if old['node'] != node:
                    raise ValueError('node mapping immutable')
                return
            c.execute('INSERT INTO workload_node VALUES (?,?,?)',(cluster,pool,node))

    def _admission(self,c,tenant,hold,now):
        h = c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,hold)).fetchone()
        if not h or h['state']!='held' or not h['start']<=now<h['end']:
            raise ValueError('active reservation required')
        p = c.execute('SELECT * FROM federation_pool WHERE cluster=? AND pool=?',
                      (h['cluster'],h['pool'])).fetchone()
        if (not p or not p['ready'] or not 0<=now-p['observed']<=30
                or self.federation.blocked(c,h['cluster'],h['pool'])):
            raise ValueError('pool unavailable or fenced')
        group=c.execute('SELECT gang FROM gang_pool WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
        if group:
            # Admission of any member requires fresh capacity across the
            # entire reserved gang, not just the node receiving this Job.
            siblings=c.execute("""SELECT h.state,h.count AS held_count,h.request,p.* FROM gang_pool g
                JOIN federation_pool p ON p.cluster=g.cluster AND p.pool=g.pool
                LEFT JOIN federation_hold h ON h.tenant=g.tenant AND h.id=g.hold
                WHERE g.tenant=? AND g.gang=?""",(tenant,group['gang'])).fetchall()
            for sibling in siblings:
                if (sibling['state']!='held' or not sibling['ready'] or not 0<=now-sibling['observed']<=30
                        or sibling['held_count']>sibling['count'] or not set(json.loads(sibling['request'])['datasets']).issubset(json.loads(sibling['datasets']))
                        or self.federation.blocked(c,sibling['cluster'],sibling['pool'])):
                    raise ValueError('gang member unavailable')
            if any(s['held_count'] is None for s in siblings):
                raise ValueError('gang hold missing')
        request=json.loads(h['request'])
        if not set(request['datasets']).issubset(json.loads(p['datasets'])):
            raise ValueError('dataset locality unavailable')
        holds=c.execute("""SELECT count,start,end FROM federation_hold
            WHERE cluster=? AND pool=? AND state='held' AND start<? AND end>?""",
                        (h['cluster'],h['pool'],h['end'],now))
        if peak(holds,now,h['end']) > p['count']:
            raise ValueError('capacity reduction conflicts with reservations')
        n=c.execute('SELECT node FROM workload_node WHERE cluster=? AND pool=?',
                    (h['cluster'],h['pool'])).fetchone()
        ns=c.execute('SELECT namespace FROM workload_namespace WHERE tenant=? AND cluster=?',
                     (tenant,h['cluster'])).fetchone()
        if not n or not ns:
            raise ValueError('trusted single-node and namespace mappings required')
        return h,p,n['node'],ns['namespace']

    def prepare(self, tenant, hold, *, image, command, now):
        tenant,hold=label(tenant),label(hold)
        integer(now,0,MAX_TIME)
        fingerprint=digest([tenant,hold,image,command])
        with self.store.tx() as c:
            h,p,node,namespace=self._admission(c,tenant,hold,now)
            recovery=c.execute('SELECT * FROM recovery_execution WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
            if recovery:
                config=json.loads(recovery['config'])
                if recovery['state']!='active' or (image,command)!=(config['image'],config['command']):
                    raise ValueError('verified recovery activation and approved workload required')
                fingerprint=digest([tenant,hold,image,command,recovery['manifest'],recovery['attempt'],recovery['generation'],config['pvc_uid']])
            old=c.execute('SELECT * FROM workload_binding WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
            if old and (old['fingerprint'] != fingerprint or old['state']!='prepared'):
                raise ValueError('binding already used or conflicting workload')
            name='gryvia-'+digest([tenant,hold,h['cluster']])[:48]
            job=render_job(namespace,name,image,node,p['resource'],h['count'],command,
                           timeout=min(86400,h['end']-now))
            identity=c.execute('SELECT * FROM workload_node_identity WHERE cluster=? AND pool=?',
                               (h['cluster'],h['pool'])).fetchone()
            if identity:
                # This toleration is scoped to the reservation's tenant;
                # admission policy must prevent arbitrary workloads using it.
                job['spec']['template']['spec']['tolerations']=[
                    {'key':'gryvia.io/dedicated','operator':'Equal','value':tenant,'effect':'NoSchedule'}]
            annotations={'gryvia.io/binding':fingerprint,'gryvia.io/reservation-end':str(h['end'])}
            if recovery:
                pod=job['spec']['template']['spec']
                pod['volumes']=[{'name':'checkpoint','persistentVolumeClaim':{'claimName':config['pvc'],'readOnly':False}}]
                container=pod['containers'][0]
                container['volumeMounts']=[{'name':'checkpoint','mountPath':'/gryvia/checkpoint','readOnly':False}]
                env={'GRYVIA_FENCED_ROOT':'/gryvia/checkpoint','GRYVIA_FENCED_STORE_ID':recovery['store_id'],
                     'GRYVIA_FENCED_GENERATION':str(recovery['generation']),'GRYVIA_FENCED_ATTEMPT':recovery['attempt'],
                     'GRYVIA_JOB_UID':config['logical_job'],'GRYVIA_MODEL_DIGEST':config['model'],
                     'GRYVIA_DATASET_DIGEST':config['dataset'],'GRYVIA_TRAIN_DEVICE':'cuda'}
                container['env']=[{'name':k,'value':v} for k,v in sorted(env.items())]
                annotations.update({'gryvia.io/checkpoint-manifest':recovery['manifest'],
                                    'gryvia.io/checkpoint-pvc-uid':config['pvc_uid']})

            job['metadata']['annotations']=annotations
            job['spec']['template']['metadata']['annotations']=dict(annotations)
            if not old:
                c.execute('''INSERT INTO workload_binding
                    (tenant,hold,cluster,namespace,name,fingerprint,image,command,created,state)
                    VALUES (?,?,?,?,?,?,?,?,?,'prepared')''',
                    (tenant,hold,h['cluster'],namespace,name,fingerprint,image,json.dumps(command),now))
            return dict(cluster=h['cluster'],pool=h['pool'],hold=hold,fingerprint=fingerprint,
                        not_after=h['end'],manifest=job)

    def get(self,tenant,hold):
        with self.store.tx() as c:
            row=c.execute('SELECT * FROM workload_binding WHERE tenant=? AND hold=?',
                          (label(tenant),label(hold))).fetchone()
            if not row:
                raise ValueError('unknown binding')
            # Do not echo operator-provided image arguments to tenant tokens.
            return {k:row[k] for k in ('tenant','hold','cluster','namespace','name','fingerprint','created','state','uid')}

    def submitted(self,tenant,hold,*,uid,fingerprint):
        """Record externally verified Job identity, even after fence/expiry.

        A late receipt is evidence of an actual submission, not authorization
        to submit. External reconciliation must stop unauthorized/expired Jobs.
        """
        uid=label(uid)
        tenant,hold=label(tenant),label(hold)
        with self.store.tx() as c:
            row=c.execute('SELECT * FROM workload_binding WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
            if not row or row['fingerprint']!=fingerprint:
                raise ValueError('binding mismatch')
            if row['uid'] is not None and row['uid']!=uid:
                raise ValueError('Job identity mismatch')
            if row['state']=='prepared':
                c.execute("UPDATE workload_binding SET state='submitted',uid=? WHERE tenant=? AND hold=?",
                          (uid,tenant,hold))
        return self.get(tenant,hold)

    def finished(self,tenant,hold,*,uid,confirmed_no_workloads):
        if confirmed_no_workloads is not True:
            raise ValueError('workload termination must be independently verified')
        tenant,hold,uid=label(tenant),label(hold),label(uid)
        with self.store.tx() as c:
            row=c.execute('SELECT * FROM workload_binding WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
            if not row or row['uid']!=uid or row['state'] not in ('submitted','finished'):
                raise ValueError('Job identity mismatch')
            c.execute("UPDATE workload_binding SET state='finished' WHERE tenant=? AND hold=?",(tenant,hold))
        return self.get(tenant,hold)

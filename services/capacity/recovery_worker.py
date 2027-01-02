"""Opt-in durable fenced checkpoint restore and Kubernetes execution handoff."""
import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from bursting import canonical
from capacity import Capacity, integer
from federated import MAX_TIME, label
from kube_executor import Executor
from recovery import Recovery, checkpoint_module
from runtime import DNS, IMAGE, render_job


def timestamp(value):
    return datetime.fromisoformat(value).timestamp()


class RestoreWorker:
    def __init__(self,store,clock=None):
        self.store=store
        self.recovery=Recovery(store)
        self.binding=self.recovery.binding
        self.clock=clock or (lambda:int(time.time()))
        self.executor=Executor(store,{},clock=self.clock)

    def enroll(self,tenant,target,config):
        """Pin an administrator-approved archive, private mount and trainer."""
        tenant,target=label(tenant),label(target)
        root=Path(config['root'])
        if not root.is_absolute() or root.is_symlink() or root.resolve()==Path('/'):
            raise ValueError('private absolute checkpoint root required')
        root=str(root.resolve())
        if not DNS.fullmatch(config['pvc']):
            raise ValueError('valid PVC name required')
        label(config['pvc_uid'])
        if not isinstance(config['archive'],str) or not config['archive'].startswith(('file:///','s3://')):
            raise ValueError('approved archive URI required')
        if not IMAGE.fullmatch(config['image']):
            raise ValueError('digest-pinned trainer required')
        if config.get('mount_attested') is not True:
            raise ValueError('operator must attest supervisor and PVC share the same private store')
        now=self.clock()
        with self.store.tx() as c:
            transfer=c.execute('SELECT * FROM recovery_transfer WHERE tenant=? AND target=?',(tenant,target)).fetchone()
            if not transfer:
                raise ValueError('approved recovery transfer required')
            approval=json.loads(transfer['approval'])
            h=c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,target)).fetchone()
            ident=c.execute('SELECT * FROM recovery_identity WHERE tenant=? AND hold=?',(tenant,transfer['source'])).fetchone()
            ns=c.execute('SELECT namespace FROM workload_namespace WHERE tenant=? AND cluster=?',(tenant,h['cluster'])).fetchone()
            if not ns or config['cluster']!=h['cluster'] or config['namespace']!=ns['namespace'] or config['store_id']!=approval['destinationStoreID']:
                raise ValueError('destination scope mismatch')
            # Validate trainer command without executing it.
            render_job(ns['namespace'],'recovery-check',config['image'],'node',
                       json.loads(h['request'])['resource'],h['count'],config['command'])
            selected={k:config[k] for k in ('archive','pvc','pvc_uid','image','command','cluster','namespace','store_id')}
            selected.update(logical_job=ident['logical_job'],model=ident['model'],dataset=ident['dataset'])
            attempt='restore-'+hashlib.sha256(canonical([tenant,target,transfer['manifest']]).encode()).hexdigest()[:48]
            gen=approval['sourceFencedGeneration']+1
            row=c.execute('SELECT * FROM recovery_execution WHERE tenant=? AND hold=?',(tenant,target)).fetchone()
            if row:
                if (row['config'],row['root'],row['attempt'],row['generation'])!=(canonical(selected),root,attempt,gen):
                    raise ValueError('conflicting restore enrollment')
                return
            if h['state']!='held' or now>=h['end'] or not timestamp(approval['approvedAt'])<=now<=timestamp(approval['approvedAt'])+3600:
                raise ValueError('expired recovery target or approval')
            if c.execute('SELECT 1 FROM workload_binding WHERE tenant=? AND hold=?',(tenant,target)).fetchone():
                raise ValueError('target workload already prepared')
            # Disallow overlapping supervisor roots, not merely identical roots.
            for existing in c.execute('SELECT root,config FROM recovery_execution'):
                old_config=json.loads(existing['config'])
                if (old_config['cluster'],old_config['pvc_uid'])==(selected['cluster'],selected['pvc_uid']):
                    raise ValueError('checkpoint PVC already assigned')
                other=Path(existing['root'])
                if Path(root) in other.parents or other in Path(root).parents or Path(root)==other:
                    raise ValueError('checkpoint roots must be independent')
            c.execute('INSERT INTO recovery_execution VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                      (tenant,target,transfer['source'],transfer['manifest'],canonical(selected),root,
                       selected['store_id'],attempt,gen,'queued',now))

    def _rows(self):
        with self.store.tx() as c:
            return [dict(r) for r in c.execute('SELECT * FROM recovery_execution ORDER BY updated,tenant,hold')]

    def status(self):
        return [{k:r[k] for k in ('tenant','hold','source','manifest','store_id','generation','state','updated')}
                for r in self._rows()]

    def _check(self,c,row,now):
        h,*_=self.binding._admission(c,row['tenant'],row['hold'],now)
        transfer=c.execute('SELECT * FROM recovery_transfer WHERE tenant=? AND target=?',(row['tenant'],row['hold'])).fetchone()
        if (not transfer or transfer['source']!=row['source'] or transfer['manifest']!=row['manifest']):
            raise ValueError('recovery transfer mismatch')
        approval=json.loads(transfer['approval'])
        if not timestamp(approval['approvedAt'])<=now<=timestamp(approval['approvedAt'])+3600:
            raise ValueError('restore approval expired')
        return dict(h),approval

    def _activate(self,row):
        now=self.clock()
        with self.store.tx() as c:
            h,approval=self._check(c,row,now)
        cfg=json.loads(row['config'])
        replica=checkpoint_module()
        dest=replica.CheckpointStore(row['root'],row['store_id'],cfg['logical_job'],cfg['model'],cfg['dataset'])
        archive=replica.archive_for(cfg['archive'])
        # Manifest and full rank data are reverified during restore. The
        # activation claim is durable before begin, enabling crash replay.
        imported=dict(storeID=approval['sourceStoreID'],manifestSHA256=row['manifest'],
                      sourceFencedGeneration=approval['sourceFencedGeneration'],
                      fenceReference=approval['fenceReference'])
        state=dest.status()
        if state['attempt'] is None:
            ref=replica.restore(dest,archive,row['manifest'],approval,datetime.fromtimestamp(now,timezone.utc))
        else:
            # Only recover a prior successful begin for this claimed attempt.
            if row['state']!='activating' or (state['generation'],state['attempt'],state['worldSize'])!=(row['generation'],row['attempt'],h['count']):
                raise ValueError('unexpected active checkpoint destination')
            ref=state['latest']
        expected=dict(imported,checkpoint=ref)
        state=dest.status()
        if state['importedFrom']!=expected or state['latest']!=ref or state['sealedTo'] is not None:
            raise ValueError('checkpoint import lineage mismatch')
        verified=dest.verify_latest()
        if not verified or verified['worldSize']!=h['count']:
            raise ValueError('restored checkpoint world size mismatch')
        with self.store.tx() as c:
            self._check(c,row,self.clock())
            current=c.execute('SELECT state FROM recovery_execution WHERE tenant=? AND hold=?',(row['tenant'],row['hold'])).fetchone()
            if current['state']=='active':
                return
            c.execute("UPDATE recovery_execution SET state='activating',updated=? WHERE tenant=? AND hold=?",
                      (self.clock(),row['tenant'],row['hold']))
        generation=dest.begin(row['generation']-1,row['attempt'],h['count'])
        if generation!=row['generation']:
            raise ValueError('unexpected activated generation')
        with self.store.tx() as c:
            self._check(c,row,self.clock())
            c.execute("UPDATE recovery_execution SET state='active',updated=? WHERE tenant=? AND hold=? AND state='activating'",
                      (self.clock(),row['tenant'],row['hold']))

    def _dispatch(self,row):
        # A persistent enrollment is sufficient: existing executor reconciles
        # POST uncertainty, node/PVC identity, and absolute reservation expiry.
        with self.store.tx() as c:
            existing=c.execute('SELECT 1 FROM workload_execution WHERE tenant=? AND hold=?',(row['tenant'],row['hold'])).fetchone()
            if existing:
                return 'enrolled'
            h,approval=self._check(c,row,self.clock())
        config=json.loads(row['config'])
        replica=checkpoint_module()
        dest=replica.CheckpointStore(row['root'],row['store_id'],config['logical_job'],config['model'],config['dataset'])
        state=dest.status()
        if ((state['generation'],state['attempt'],state['worldSize'])!=(row['generation'],row['attempt'],h['count'])
                or state['sealedTo'] is not None or not state['importedFrom']
                or state['importedFrom']['manifestSHA256']!=row['manifest']
                or state['latest']!=state['importedFrom']['checkpoint']
                or not dest.verify_latest()):
            raise ValueError('activated checkpoint changed before workload enrollment')
        self.binding.prepare(row['tenant'],row['hold'],image=config['image'],command=config['command'],now=self.clock())
        self.executor.enroll(row['tenant'],row['hold'])
        return 'enrolled'

    def tick(self):
        counts={}
        for row in self._rows():
            try:
                if row['state']!='active':
                    self._activate(row)
                outcome=self._dispatch(row)
            except (ValueError,RuntimeError,OSError,KeyError,TypeError):
                outcome='pending'
            counts[outcome]=counts.get(outcome,0)+1
        return counts


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True)
    sub=p.add_subparsers(dest='action',required=True)
    en=sub.add_parser('enroll')
    en.add_argument('tenant');en.add_argument('target');en.add_argument('--config',required=True)
    sub.add_parser('status')
    sub.add_parser('tick')
    args=p.parse_args()
    worker=RestoreWorker(Capacity(Path(args.db)))
    try:
        if args.action=='enroll':
            worker.enroll(args.tenant,args.target,json.loads(Path(args.config).read_text()))
            result={'enrolled':True}
        elif args.action=='status':
            result=worker.status()
        else:
            result=worker.tick()
        print(json.dumps(result))
    except Exception:
        print('recovery orchestration failed; inspect protected operator logs',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

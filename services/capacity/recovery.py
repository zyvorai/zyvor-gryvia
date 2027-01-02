"""GPU incident quarantine and verified checkpoint recovery reservations.

The local admin CLI reuses the repository's immutable fenced checkpoint
archive verifier. Hardware/source-storage fencing remains a trusted
supervisor responsibility; the ledger never assumes a dead node is stopped.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from capacity import Capacity, integer
from federated import FederatedCapacity, MAX_TIME, label
from workload_binding import WorkloadBinding

REASONS={'ecc','xid','thermal','device-lost','node-unreachable','maintenance','other'}


def sha(value):
    if not isinstance(value,str) or len(value)!=64 or any(x not in '0123456789abcdef' for x in value):
        raise ValueError('invalid SHA256 digest')
    return value


def iso(timestamp):
    return datetime.fromtimestamp(timestamp,timezone.utc).isoformat()


def checkpoint_module():
    # Use the existing byte-level verifier, not a second manifest parser.
    path=Path(__file__).resolve().parents[2]/'examples'/'training'
    if str(path) not in sys.path:
        sys.path.insert(0,str(path))
    import fenced_replica
    return fenced_replica


class Recovery:
    def __init__(self,store):
        self.store=store
        self.binding=WorkloadBinding(store)
        self.federation=self.binding.federation
        with store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS recovery_identity(
                tenant TEXT NOT NULL,hold TEXT NOT NULL,uid TEXT NOT NULL,logical_job TEXT NOT NULL,
                model TEXT NOT NULL,dataset TEXT NOT NULL,source_store TEXT NOT NULL,rpo INTEGER NOT NULL,
                PRIMARY KEY(tenant,hold),FOREIGN KEY(tenant,hold) REFERENCES workload_binding(tenant,hold))''')
            c.execute('''CREATE TABLE IF NOT EXISTS recovery_transfer(
                tenant TEXT NOT NULL,source TEXT NOT NULL,target TEXT NOT NULL,incident TEXT NOT NULL,
                manifest TEXT NOT NULL,request TEXT NOT NULL,approval TEXT NOT NULL,
                PRIMARY KEY(tenant,source),UNIQUE(tenant,target),
                FOREIGN KEY(tenant,source) REFERENCES recovery_identity(tenant,hold),
                FOREIGN KEY(tenant,target) REFERENCES federation_hold(tenant,id))''')

    def quarantine(self,cluster,pool,incident,reason,observed,*,now):
        cluster,pool,incident=map(label,(cluster,pool,incident))
        integer(now,0,MAX_TIME); integer(observed,0,now)
        if reason not in REASONS:
            raise ValueError('unknown incident reason')
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM federation_quarantine WHERE cluster=? AND pool=? AND incident=?',
                          (cluster,pool,incident)).fetchone()
            if old:
                if (old['reason'],old['observed'])!=(reason,observed):
                    raise ValueError('conflicting incident replay')
                return dict(old)
            last=c.execute('SELECT MAX(observed) FROM federation_quarantine WHERE cluster=? AND pool=?',
                           (cluster,pool)).fetchone()[0]
            if last is not None and observed<=last:
                raise ValueError('stale incident')
            c.execute('INSERT INTO federation_quarantine VALUES (?,?,?,?,?,NULL)',(cluster,pool,incident,reason,observed))
            return dict(c.execute('SELECT * FROM federation_quarantine WHERE cluster=? AND pool=? AND incident=?',
                                  (cluster,pool,incident)).fetchone())

    def clear(self,cluster,pool,incident,*,diagnostics_passed,confirmed_no_workloads,now):
        cluster,pool,incident=map(label,(cluster,pool,incident))
        integer(now,0,MAX_TIME)
        if diagnostics_passed is not True or confirmed_no_workloads is not True:
            raise ValueError('verified diagnostics and drain required')
        with self.store.tx() as c:
            q=c.execute('SELECT * FROM federation_quarantine WHERE cluster=? AND pool=? AND incident=?',
                        (cluster,pool,incident)).fetchone()
            if not q:
                raise ValueError('unknown incident')
            if q['cleared'] is not None:
                return dict(q)
            p=c.execute('SELECT * FROM federation_pool WHERE cluster=? AND pool=?',(cluster,pool)).fetchone()
            if not p['ready'] or p['count']<1 or not q['observed']<p['observed']<=now or now-p['observed']>30:
                raise ValueError('fresh post-incident healthy inventory required')
            if c.execute("""SELECT 1 FROM federation_hold WHERE cluster=? AND pool=? AND state='held'
                AND end>? LIMIT 1""",(cluster,pool,now)).fetchone():
                raise ValueError('unexpired reservations remain')
            c.execute('UPDATE federation_quarantine SET cleared=? WHERE cluster=? AND pool=? AND incident=?',
                      (now,cluster,pool,incident))
            return dict(c.execute('SELECT * FROM federation_quarantine WHERE cluster=? AND pool=? AND incident=?',
                                  (cluster,pool,incident)).fetchone())

    def incidents(self):
        with self.store.tx() as c:
            return [dict(r) for r in c.execute('SELECT * FROM federation_quarantine ORDER BY observed,cluster,pool')]

    def register(self,tenant,hold,*,logical_job,model,dataset,source_store,rpo):
        tenant,hold,logical_job,source_store=map(label,(tenant,hold,logical_job,source_store))
        sha(model); sha(dataset); integer(rpo,0,86400*30)
        with self.store.tx() as c:
            b=c.execute('SELECT * FROM workload_binding WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
            if not b or not b['uid']:
                raise ValueError('confirmed source Job identity required')
            record=(tenant,hold,b['uid'],logical_job,model,dataset,source_store,rpo)
            old=c.execute('SELECT * FROM recovery_identity WHERE tenant=? AND hold=?',(tenant,hold)).fetchone()
            if old:
                if tuple(old)!=record:
                    raise ValueError('recovery identity immutable')
                return
            h=c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,hold)).fetchone()
            if b['state']!='submitted' or h['state']!='held' or self.federation.blocked(c,h['cluster'],h['pool']):
                raise ValueError('register checkpoint identity while workload is submitted and unfenced')
            c.execute('INSERT INTO recovery_identity VALUES (?,?,?,?,?,?,?,?)',record)

    @staticmethod
    def _result(c,row):
        hold=c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(row['tenant'],row['target'])).fetchone()
        return dict(source=row['source'],target=FederatedCapacity._result(hold),manifest=row['manifest'],
                    restore_approval=json.loads(row['approval']))

    def recover(self,tenant,source,target,*,archive,manifest,incident,destination_cluster,
                destination_store,source_fenced_generation,fence_reference,fenced_at,
                source_permanently_fenced,start,max_charge,now=None):
        tenant,source,target,incident,destination_cluster,destination_store,fence_reference=map(
            label,(tenant,source,target,incident,destination_cluster,destination_store,fence_reference))
        sha(manifest); integer(start,0,MAX_TIME)
        integer(max_charge,0,10**30); integer(fenced_at,0,MAX_TIME)
        integer(source_fenced_generation,1,MAX_TIME)
        if source_permanently_fenced is not True or source==target:
            raise ValueError('explicit permanent source fence and fresh target hold required')
        args=json.dumps(dict(target=target,manifest=manifest,incident=incident,destination_cluster=destination_cluster,
             destination_store=destination_store,source_fenced_generation=source_fenced_generation,
             fence_reference=fence_reference,fenced_at=fenced_at,start=start,max_charge=max_charge),sort_keys=True)
        # Verify outside the write transaction. The immutable archive manifest
        # and each rank blob are streamed and checked by the existing verifier.
        replica=checkpoint_module()
        m=replica.verify(replica.archive_for(archive),manifest)
        record=m['record']
        commit=datetime.fromisoformat(record['committedAt'].replace('Z','+00:00'))
        now=int(time.time()) if now is None else now
        integer(now,0,MAX_TIME); integer(fenced_at,0,now)
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM recovery_transfer WHERE tenant=? AND source=?',(tenant,source)).fetchone()
            if old:
                if old['request']!=args:
                    raise ValueError('conflicting recovery replay')
                return self._result(c,old)
            if c.execute('SELECT 1 FROM gang_pool WHERE tenant=? AND hold=?',(tenant,source)).fetchone():
                raise ValueError('gang recovery requires coordinated gang replacement')
            ident=c.execute('SELECT * FROM recovery_identity WHERE tenant=? AND hold=?',(tenant,source)).fetchone()
            h=c.execute('SELECT * FROM federation_hold WHERE tenant=? AND id=?',(tenant,source)).fetchone()
            b=c.execute('SELECT * FROM workload_binding WHERE tenant=? AND hold=?',(tenant,source)).fetchone()
            if not ident or not h or not b or b['uid']!=ident['uid'] or b['state']!='finished' or h['state']!='held':
                raise ValueError('registered source and confirmed workload termination required')
            q=c.execute('''SELECT * FROM federation_quarantine WHERE cluster=? AND pool=? AND incident=?
                AND cleared IS NULL''',(h['cluster'],h['pool'],incident)).fetchone()
            if not q or not h['start']<=q['observed']<=fenced_at or not now<=start<h['end']:
                raise ValueError('active incident and unexpired recovery window required')
            if destination_cluster==h['cluster'] or destination_store==ident['source_store']:
                raise ValueError('independent recovery cluster and storage required')
            identity={'jobUID':ident['logical_job'],'modelDigest':ident['model'],'datasetDigest':ident['dataset']}
            if (record['identity']!=identity or m['sourceStoreID']!=ident['source_store']
                    or record['worldSize']!=h['count'] or source_fenced_generation<m['sourceGeneration']):
                raise ValueError('checkpoint lineage, world size or fence mismatch')
            incident_time=datetime.fromtimestamp(q['observed'],timezone.utc)
            if not commit<=incident_time or (incident_time-commit).total_seconds()>ident['rpo']:
                raise ValueError('checkpoint outside recovery point objective')
            if c.execute('SELECT 1 FROM federation_hold WHERE tenant=? AND id=?',(tenant,target)).fetchone():
                raise ValueError('target reservation identity already used')
            req=json.loads(h['request'])
            req.update(start=start,end=h['end'],max_charge=max_charge,
                       exclude_clusters=sorted(set(req['exclude_clusters'])|{h['cluster']}))
            # Source has verified terminal receipt and permanent storage fence.
            # Release its logical future capacity and admit the replacement
            # atomically. Rollback preserves original hold on any failure.
            c.execute("UPDATE federation_hold SET state='recovered' WHERE tenant=? AND id=?",(tenant,source))
            plan=self.federation._plan(c,tenant,req,now,30,recovery_source=source)
            choices=[p for p in plan['candidates'] if p['cluster']==destination_cluster
                     and c.execute('SELECT 1 FROM workload_node WHERE cluster=? AND pool=?',(p['cluster'],p['pool'])).fetchone()
                     and c.execute('SELECT 1 FROM workload_namespace WHERE tenant=? AND cluster=?',(tenant,p['cluster'])).fetchone()]
            if not choices:
                raise ValueError('no eligible mapped recovery capacity')
            p=choices[0]
            c.execute('INSERT INTO federation_hold VALUES (?,?,?,?,?,?,?,?,?,?)',
                      (tenant,target,p['cluster'],p['pool'],h['count'],start,h['end'],
                       json.dumps(req,sort_keys=True,separators=(',',':')),p['rate'],'held'))
            c.execute('UPDATE federation_standby SET target=? WHERE cluster=? AND pool=? AND tenant=? AND source=? AND target IS NULL',
                      (target,p['cluster'],p['pool'],tenant,source))
            approval=dict(manifestSHA256=manifest,sourceStoreID=ident['source_store'],
                destinationStoreID=destination_store,sourcePermanentlyFenced=True,
                sourceFencedGeneration=source_fenced_generation,fenceReference=fence_reference,
                incidentAt=iso(q['observed']),fencedAt=iso(fenced_at),approvedAt=iso(now),rpoSeconds=ident['rpo'])
            c.execute('INSERT INTO recovery_transfer VALUES (?,?,?,?,?,?,?)',
                      (tenant,source,target,incident,manifest,args,json.dumps(approval,sort_keys=True)))
            return self._result(c,c.execute('SELECT * FROM recovery_transfer WHERE tenant=? AND source=?',(tenant,source)).fetchone())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',required=True)
    parser.add_argument('action',choices=['quarantine','clear','incidents','register','recover'])
    parser.add_argument('--request',help='trusted JSON request file (never a tenant-supplied path)')
    args=parser.parse_args()
    engine=Recovery(Capacity(Path(args.db)))
    if args.action=='incidents':
        print(json.dumps(engine.incidents()))
        return
    if not args.request:
        parser.error('--request is required')
    params=json.loads(Path(args.request).read_text())
    params.pop('now',None)
    if args.action not in ('register','recover'):
        params['now']=int(time.time())
    result=getattr(engine,args.action)(**params)
    print(json.dumps(result))


if __name__=='__main__':
    main()

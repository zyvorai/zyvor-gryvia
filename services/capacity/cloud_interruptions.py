"""Trusted host interruption detection and durable control-plane intake.

The worker reads fixed metadata endpoints locally. Transport must authenticate
the host and authorize its immutable cloud instance; intake is admin-only.
"""
import argparse
import hashlib
import json
import re
import sys
import time
import uuid
from pathlib import Path
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

from bursting import Bursting, canonical
from capacity import Capacity, integer
from cloud_adapters import cid
from federated import MAX_TIME, label
from workload_binding import WorkloadBinding

AZURE='http://169.254.169.254/metadata/'
GCP='http://169.254.169.254/computeMetadata/v1/'
KINDS={'azure':{'Preempt','Terminate','Redeploy','Reboot','Freeze'},'gcp':{'preempted'}}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


class Metadata:
    def __init__(self,provider):
        if provider not in KINDS:
            raise ValueError('unsupported provider')
        self.provider=provider
        self.opener=build_opener(ProxyHandler({}),NoRedirect())

    def read(self,key):
        paths={
            'azure':{'identity':'instance/compute?api-version=2021-02-01',
                     'events':'scheduledevents?api-version=2020-07-01'},
            'gcp':{'id':'instance/id','name':'instance/name','zone':'instance/zone',
                   'project':'project/project-id','preempted':'instance/preempted'}}
        path=paths[self.provider][key]
        base,header=(AZURE,{'Metadata':'true'}) if self.provider=='azure' else (GCP,{'Metadata-Flavor':'Google'})
        with self.opener.open(Request(base+path,headers=header),timeout=3) as response:
            if self.provider=='gcp' and response.headers.get('Metadata-Flavor')!='Google':
                raise ValueError('unexpected metadata response')
            raw=response.read(65537)
        if len(raw)>65536:
            raise ValueError('oversized metadata response')
        return json.loads(raw) if self.provider=='azure' else raw.decode().strip()


def collect(provider,metadata,now):
    integer(now,0,MAX_TIME)
    receipts=[]
    if provider=='azure':
        identity=metadata.read('identity')
        uid=str(uuid.UUID(identity['vmId']))
        scope='/'.join((str(uuid.UUID(identity['subscriptionId'])),label(identity['resourceGroupName']),
                        label(identity['location'])))
        name=label(identity['name'])
        events=metadata.read('events')['Events']
        if not isinstance(events,list) or len(events)>256:
            raise ValueError('invalid scheduled events')
        for e in events:
            if (e['EventType'] not in KINDS[provider] or e['EventStatus'] not in ('Scheduled','Started')
                    or e['ResourceType']!='VirtualMachine' or name.lower() not in
                    [r.lower() for r in e['Resources']]):
                continue
            receipts.append(dict(provider=provider,scope=scope,name=name,uid=uid,
                                 event_id=label(e['EventId']),kind=e['EventType'],observed=now))
    elif provider=='gcp':
        preempted=metadata.read('preempted')
        if preempted not in ('TRUE','FALSE'):
            raise ValueError('invalid preemption status')
        if preempted=='TRUE':
            uid=metadata.read('id')
            if not re.fullmatch(r'[0-9]{1,32}',uid):
                raise ValueError('invalid GCP UID')
            name=label(metadata.read('name'))
            zone=metadata.read('zone').split('/')
            if len(zone)!=4 or zone[0]!='projects' or zone[2]!='zones':
                raise ValueError('invalid GCP zone')
            scope=label(metadata.read('project'))+'/'+label(zone[3])
            receipts.append(dict(provider=provider,scope=scope,name=name,uid=uid,
                                 event_id='preempted-'+uid,kind='preempted',observed=now))
    else:
        raise ValueError('unsupported provider')
    return receipts


class Intake:
    def __init__(self,store,journal):
        self.store,self.journal=store,journal
        self.b=Bursting(store)
        WorkloadBinding(store)
        with store.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS cloud_interruption(
                incident TEXT PRIMARY KEY,tenant TEXT NOT NULL,burst TEXT NOT NULL,
                provider TEXT NOT NULL,scope TEXT NOT NULL,uid TEXT NOT NULL,event_id TEXT NOT NULL,
                kind TEXT NOT NULL,observed INTEGER NOT NULL,received INTEGER NOT NULL,
                FOREIGN KEY(tenant,burst) REFERENCES burst_intent(tenant,id))""")

    def accept(self,receipt,*,now):
        integer(now,0,MAX_TIME)
        provider=receipt['provider']
        if provider not in KINDS or receipt['kind'] not in KINDS[provider]:
            raise ValueError('unsupported interruption')
        kind=receipt['kind']
        observed=integer(receipt['observed'],max(0,now-60),now)
        event_id=label(receipt['event_id'])
        uid=label(receipt['uid'])
        name=label(receipt['name'])
        scope=receipt['scope']
        if not isinstance(scope,str) or not 1<=len(scope)<=400:
            raise ValueError('invalid scope')
        # Azure ARM resource group and location names are case insensitive.
        def normalized(s):
            return s.lower() if provider=='azure' else s
        with self.journal.tx() as j:
            rows=j.execute('SELECT * FROM cloud_launch WHERE provider=? AND uid=? AND attempted=1',
                           (provider,uid)).fetchall()
            matches=[dict(r) for r in rows if normalized(r['scope'])==normalized(scope)
                     and 'gryvia-'+r['token'][:48]==(name.lower() if provider=='azure' else name)]
        if len(matches)!=1:
            raise ValueError('no unique tracked cloud allocation')
        row=matches[0]
        envelope=json.loads(row['spec'])
        identity=provider+'-'+hashlib.sha256(canonical([row['scope'],row['token'],uid]).encode()).hexdigest()
        incident='cloud-'+hashlib.sha256(canonical([provider,row['scope'],uid,event_id]).encode()).hexdigest()
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM cloud_interruption WHERE incident=?',(incident,)).fetchone()
            if old:
                if old['kind']!=kind:
                    raise ValueError('conflicting interruption replay')
                return dict(old)
            intent=c.execute("""SELECT b.*,o.provider,o.region FROM burst_intent b JOIN burst_offer o ON o.id=b.offer
                WHERE b.instance=?""",(identity,)).fetchone()
            if (not intent or intent['state'] not in ('ready','draining') or intent['provider']!=provider
                    or intent['region']!=envelope['region'] or intent['cluster']!=envelope['cluster']
                    or intent['pool']!=identity or row['token']!=cid(dict(intent),'provision')
                    or observed<intent['created']):
                raise ValueError('interruption does not match active registered pool')
            cluster,pool=intent['cluster'],intent['pool']
            c.execute('INSERT OR IGNORE INTO federation_pool_fence VALUES (?,?)',(cluster,pool))
            # A unique, persistent incident supports the existing verified
            # checkpoint recovery engine. Do not mark workloads terminated.
            c.execute('INSERT INTO federation_quarantine VALUES (?,?,?,?,?,NULL)',
                      (cluster,pool,incident,'maintenance',observed))
            c.execute("UPDATE burst_intent SET state='draining',updated=? WHERE tenant=? AND id=?",
                      (now,intent['tenant'],intent['id']))
            self.b._event(c,intent['tenant'],intent['id'],'notice',now)
            self.b._event(c,intent['tenant'],intent['id'],'draining',now)
            c.execute('INSERT INTO cloud_interruption VALUES (?,?,?,?,?,?,?,?,?,?)',
                      (incident,intent['tenant'],intent['id'],provider,row['scope'],uid,event_id,kind,observed,now))
            return dict(c.execute('SELECT * FROM cloud_interruption WHERE incident=?',(incident,)).fetchone())

    def pending(self,*,now):
        """Recovery worklist, not an authorization to restore or launch."""
        integer(now,0,MAX_TIME)
        with self.store.tx() as c:
            events=c.execute("""SELECT e.*,b.cluster,b.pool,b.state AS burst_state FROM cloud_interruption e
                JOIN burst_intent b ON b.tenant=e.tenant AND b.id=e.burst
                JOIN federation_quarantine q ON q.cluster=b.cluster AND q.pool=b.pool AND q.incident=e.incident
                WHERE q.cleared IS NULL AND b.state IN ('draining','terminating') ORDER BY e.observed,e.incident""").fetchall()
            result=[]
            for event in events:
                holds=c.execute("""SELECT h.id,h.count,h.start,h.end,h.request,h.rate,w.state AS binding_state,w.uid
                    FROM federation_hold h LEFT JOIN workload_binding w ON w.tenant=h.tenant AND w.hold=h.id
                    WHERE h.cluster=? AND h.pool=? AND h.tenant=? AND h.state='held' AND h.end>?
                    ORDER BY h.end,h.id""",(event['cluster'],event['pool'],event['tenant'],now)).fetchall()
                work=[]
                for h in holds:
                    req=json.loads(h['request'])
                    elapsed=max(0,now-h['start'])
                    req.update(start=max(now,h['start']),
                               max_charge=max(0,req['max_charge']-h['rate']*h['count']*elapsed),
                               exclude_clusters=sorted(set(req['exclude_clusters'])|{event['cluster']}))
                    plan=self.b.federation._plan(c,event['tenant'],req,now,30,
                                                  hypothetical_release=h['id'],recovery_source=h['id'])
                    candidates=[p for p in plan['candidates']
                                if c.execute('SELECT 1 FROM workload_node WHERE cluster=? AND pool=?',
                                             (p['cluster'],p['pool'])).fetchone()
                                and c.execute('SELECT 1 FROM workload_namespace WHERE tenant=? AND cluster=?',
                                              (event['tenant'],p['cluster'])).fetchone()]
                    work.append(dict(id=h['id'],count=h['count'],end=h['end'],
                                     binding_state=h['binding_state'],uid=h['uid'],needs_source_fence=True,
                                     remaining_seconds=h['end']-now,
                                     estimated_remaining_budget=req['max_charge'],
                                     replacement_candidates=candidates,
                                     replacement_advisory_only=True))
                result.append(dict(event,holds=work))
            return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('collect','accept','pending'))
    p.add_argument('--provider',choices=tuple(KINDS))
    p.add_argument('--db')
    p.add_argument('--journal')
    args=p.parse_args()
    try:
        now=int(time.time())
        if args.action=='collect':
            result=collect(args.provider,Metadata(args.provider),now)
        else:
            if not args.db or not args.journal:
                raise ValueError('capacity database and cloud journal required')
            intake=Intake(Capacity(Path(args.db)),Capacity(Path(args.journal)))
            result=intake.pending(now=now) if args.action=='pending' else intake.accept(json.loads(sys.stdin.read(65537)),now=now)
        print(json.dumps(result))
    except Exception:
        print('interruption handling failed; inspect protected operator logs',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

"""Read-only AWS tagged VM reconciliation inventory; never deletes resources."""
import argparse
import json
from pathlib import Path
import sys

from aws_adapter import token, ACCOUNT, REGION, HEX, INSTANCE
from bursting import Bursting
from capacity import Capacity, integer


def aws_orphans(store,*,account,region,clients=None,max_pages=100):
    if not isinstance(account,str) or not ACCOUNT.fullmatch(account) or not isinstance(region,str) or not REGION.fullmatch(region):
        raise ValueError('invalid AWS scope')
    integer(max_pages,1,100)
    if clients is None:
        import boto3
        session=boto3.Session(region_name=region)
        clients={name:session.client(name) for name in ('ec2','sts')}
    if clients['sts'].get_caller_identity()['Account']!=account:
        raise ValueError('AWS account mismatch')
    ec2=clients['ec2']
    if getattr(ec2.meta,'region_name',None)!=region:
        raise ValueError('AWS region mismatch')
    # Snapshot local intent and journal identities before network I/O;
    # inventory is advisory and may race new launches/reconciliation.
    Bursting(store)
    with store.tx() as c:
        intents={token(r['tenant'],r['id']):dict(r) for r in c.execute("""SELECT b.tenant,b.id,b.state,b.instance
            FROM burst_intent b JOIN burst_offer o ON o.id=b.offer WHERE o.provider='aws'""")}
        journal={}
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='aws_launch'").fetchone():
            journal={r['token']:dict(r) for r in c.execute('SELECT * FROM aws_launch WHERE account=? AND region=?',(account,region))}
    params=dict(Filters=[{'Name':'tag:gryvia:managed','Values':['true']},
        {'Name':'instance-state-name','Values':['pending','running','stopping','stopped','shutting-down']}],MaxResults=100)
    seen=set();resources={}
    for _ in range(max_pages):
        page=ec2.describe_instances(**params)
        for reservation in page.get('Reservations',[]):
            if reservation.get('OwnerId')!=account: raise ValueError('AWS ownership mismatch')
            for r in reservation['Instances']:
                iid=r["InstanceId"]
                if not isinstance(iid,str) or not INSTANCE.fullmatch(iid): raise ValueError("invalid instance identity")
                tags=r.get('Tags',[])
                tagged=[t['Value'] for t in tags if t['Key']=='gryvia:command']
                managed=[t['Value'] for t in tags if t['Key']=='gryvia:managed']
                tag=tagged[0] if len(tagged)==1 else ''
                if iid in resources: raise ValueError('duplicate instance in inventory')
                state=r['State']['Name']
                if state=='terminated': continue
                verified=managed==['true'] and bool(HEX.fullmatch(tag)) and r.get('ClientToken')==tag
                resources[iid]=dict(instance=iid,token=tag if verified else None,provider_state=state)
        cursor=page.get('NextToken')
        if not cursor: break
        if cursor in seen: raise ValueError('repeated EC2 inventory page')
        seen.add(cursor);params['NextToken']=cursor
    else:
        raise ValueError('inventory pagination incomplete')
    counts={}
    for r in resources.values():
        if r['token']:counts[r['token']]=counts.get(r['token'],0)+1
    for r in resources.values():
        tag=r['token'];j=journal.get(tag);i=intents.get(tag)
        if not tag or counts[tag]>1: reason='identity_conflict'
        elif not j and not i: reason='untracked_candidate'
        elif not j: reason='intent_without_local_journal'
        elif not i: reason='journal_without_local_intent'
        elif not j['attempted'] or (j['instance'] and j['instance']!=r['instance']) or (
                i['instance'] and i['instance']!=f"aws-{account}-{region}-{r['instance']}"):
            reason='identity_conflict'
        elif i['state'] in ('failed','terminated'):reason='terminal_intent_resource_visible'
        elif j['instance'] is None:reason='ambiguous_create_visible'
        else:reason='tracked'
        r['classification']=reason
        if i:r.update(tenant=i['tenant'],intent=i['id'],intent_state=i['state'])
    visible_tokens={r['token'] for r in resources.values()}
    unresolved=[dict(token=t,classification='attempted_not_visible_unknown') for t,j in sorted(journal.items())
                if j['attempted'] and t not in visible_tokens and (t not in intents or intents[t]['state'] not in ('failed','terminated'))]
    return dict(advisory_only=True,account=account,region=region,resources=list(resources.values()),unresolved=unresolved)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',required=True);p.add_argument('--request',required=True)
    args=p.parse_args()
    try:
        result=aws_orphans(Capacity(Path(args.db)),**json.loads(Path(args.request).read_text()))
        print(json.dumps(result))
    except Exception:
        print('orphan inventory rejected; inspect protected operator configuration',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':sys.exit(main())

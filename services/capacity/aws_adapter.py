"""Native EC2 whole-GPU burst adapter. Requires optional boto3 at runtime.

The trusted readiness/drain probe verifies Kubernetes and dataset state.
An EC2 instance being running is never sufficient to publish capacity.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from datetime import datetime
from bursting import Bursting

from burst_worker import AdapterError, ExecutableAdapter
from bursting import canonical
from capacity import Capacity, integer
from federated import label

HEX=re.compile(r'^[0-9a-f]{64}$')
INSTANCE=re.compile(r'^i-[0-9a-f]{8,17}$')
AWS_ID=re.compile(r'^(ami|subnet|sg)-[0-9a-f]{8,17}$')
ACCOUNT=re.compile(r'^\d{12}$')
REGION=re.compile(r'^[a-z]{2}(?:-[a-z0-9]+)+-\d+$')


def token(tenant, ident):
    return hashlib.sha256(canonical([tenant,ident,'provision']).encode()).hexdigest()


def aws_id(value,prefix):
    if not isinstance(value,str) or not AWS_ID.fullmatch(value) or not value.startswith(prefix+'-'):
        raise ValueError('invalid AWS resource ID')
    return value


class EC2Adapter:
    def __init__(self,store,ec2,account,config,probe,clock=None):
        self.store,self.ec2,self.probe=store,ec2,probe
        self.clock=clock or (lambda:int(time.time()))
        self.config=dict(config)
        self.account=account
        if not isinstance(account,str) or not ACCOUNT.fullmatch(account) or config['account']!=account:
            raise ValueError('AWS account mismatch')
        self.region=config['aws_region']
        if not isinstance(self.region,str) or not REGION.fullmatch(self.region):
            raise ValueError('invalid AWS region')
        self.ledger_region=label(config['region'])
        self.cluster=label(config['cluster'])
        if getattr(ec2.meta,'region_name',None)!=self.region:
            raise ValueError('EC2 client region mismatch')
        self.offers=config['offers']
        if not isinstance(self.offers,dict) or not self.offers:
            raise ValueError('offer mapping required')
        for name,offer in self.offers.items():
            label(name)
            aws_id(offer['image'],'ami'); aws_id(offer['subnet'],'subnet')
            groups=offer['security_groups']
            if not isinstance(groups,list) or not groups:
                raise ValueError('security groups required')
            for g in groups:
                aws_id(g,'sg')
            label(offer['instance_type']); label(offer['sku']); label(offer['gpu_name'])
            integer(offer['count'],1,128); integer(offer['memory']); integer(offer['max_rate'],0)
            if type(offer['spot']) is not bool:
                raise ValueError('invalid spot setting')
            if offer['spot'] and not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,6})?',offer.get('spot_max_price','')):
                raise ValueError('explicit spot price ceiling required')
        with store.tx() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS aws_launch(
                token TEXT PRIMARY KEY,account TEXT NOT NULL,region TEXT NOT NULL,
                spec TEXT NOT NULL,instance TEXT,attempted INTEGER NOT NULL)''')

    def _identity(self,instance):
        if not isinstance(instance,str) or not INSTANCE.fullmatch(instance):
            raise AdapterError('invalid EC2 instance ID')
        return 'aws-'+self.account+'-'+self.region+'-'+instance

    def _offer(self,command):
        if command['provider']!='aws' or command['region']!=self.ledger_region or command['resource']!='nvidia.com/gpu':
            raise AdapterError('unsupported provider, region or resource')
        offer=self.offers[command['offer']]
        if (command['sku']!=offer['sku'] or command['count']!=offer['count']
                or command['memory']!=offer['memory'] or command['spot']!=int(offer['spot'])
                or command['rate']>offer['max_rate']):
            raise AdapterError('offer mapping mismatch')
        return offer

    def _check_type(self,offer):
        response=self.ec2.describe_instance_types(InstanceTypes=[offer['instance_type']])
        types=response['InstanceTypes']
        if len(types)!=1 or types[0]['InstanceType']!=offer['instance_type']:
            raise AdapterError('instance type not verified')
        gpus=types[0].get('GpuInfo',{}).get('Gpus',[])
        if (len(gpus)!=1 or gpus[0]['Manufacturer']!='NVIDIA'
                or gpus[0]['Name']!=offer['gpu_name'] or gpus[0]['Count']!=offer['count']
                or gpus[0]['MemoryInfo']['SizeInMiB']<offer['memory']):
            raise AdapterError('EC2 accelerator shape mismatch')

    def _spec(self,command,offer,ident):
        tags=[{'Key':'gryvia:command','Value':ident},{'Key':'gryvia:managed','Value':'true'}]
        spec=dict(ImageId=offer['image'],InstanceType=offer['instance_type'],
                  MinCount=1,MaxCount=1,ClientToken=ident,
                  NetworkInterfaces=[dict(DeviceIndex=0,SubnetId=offer['subnet'],
                    Groups=sorted(offer['security_groups']),AssociatePublicIpAddress=False,DeleteOnTermination=True)],
                  MetadataOptions={'HttpTokens':'required','HttpEndpoint':'enabled'},
                  TagSpecifications=[dict(ResourceType='instance',Tags=tags),
                                     dict(ResourceType='volume',Tags=tags)])
        if offer.get('instance_profile'):
            spec['IamInstanceProfile']={'Name':label(offer['instance_profile'])}
        if offer['spot']:
            spec['InstanceMarketOptions']={'MarketType':'spot','SpotOptions':{
                'SpotInstanceType':'one-time','InstanceInterruptionBehavior':'terminate',
                'MaxPrice':offer['spot_max_price']}}
        return spec

    def _row(self,ident):
        with self.store.tx() as c:
            row=c.execute('SELECT * FROM aws_launch WHERE token=?',(ident,)).fetchone()
            return dict(row) if row else None

    def _claim(self,ident,spec):
        with self.store.tx() as c:
            old=c.execute('SELECT * FROM aws_launch WHERE token=?',(ident,)).fetchone()
            if old:
                if (old['account'],old['region'],old['spec'])!=(self.account,self.region,canonical(spec)):
                    raise AdapterError('launch configuration changed')
                return False
            c.execute('INSERT INTO aws_launch VALUES (?,?,?,?,NULL,1)',
                      (ident,self.account,self.region,canonical(spec)))
            return True

    def _close_unattempted(self,ident,spec):
        # Prevent a concurrent poller from claiming an expired command.
        with self.store.tx() as c:
            c.execute('INSERT OR IGNORE INTO aws_launch VALUES (?,?,?,?,NULL,0)',
                      (ident,self.account,self.region,canonical(spec)))
            row=c.execute('SELECT * FROM aws_launch WHERE token=?',(ident,)).fetchone()
            if (row['account'],row['region'],row['spec'])!=(self.account,self.region,canonical(spec)):
                raise AdapterError('launch configuration changed')
            return not row['attempted']

    def _record(self,ident,instance):
        self._identity(instance)
        with self.store.tx() as c:
            row=c.execute('SELECT * FROM aws_launch WHERE token=?',(ident,)).fetchone()
            if not row or not row['attempted'] or row['instance'] not in (None,instance):
                raise AdapterError('launch identity conflict')
            c.execute('UPDATE aws_launch SET instance=? WHERE token=?',(instance,ident))

    def _lookup(self,ident,offer):
        # EC2 describes are eventually consistent. No matches never prove
        # absence after an ambiguous create. Scope by client token and tag.
        filters=[{'Name':'client-token','Values':[ident]},
                 {'Name':'tag:gryvia:command','Values':[ident]}]
        matches=[]; cursor=None; seen=set()
        for _ in range(100):
            args={'Filters':filters}
            if cursor:
                args['NextToken']=cursor
            result=self.ec2.describe_instances(**args)
            for reservation in result.get('Reservations',[]):
                if reservation.get('OwnerId')!=self.account:
                    raise AdapterError('EC2 resource account mismatch')
                matches.extend(reservation['Instances'])
            cursor=result.get('NextToken')
            if not cursor:
                break
            if cursor in seen:
                raise AdapterError('invalid EC2 pagination')
            seen.add(cursor)
        else:
            raise AdapterError('EC2 lookup exceeded page bound')
        if len(matches)>1:
            raise AdapterError('multiple EC2 instances for one command')
        if not matches:
            return None
        instance=matches[0]
        self._verify(instance,ident,offer)
        return instance

    def _verify(self,instance,ident,offer):
        tags={t['Key']:t['Value'] for t in instance.get('Tags',[])}
        if (instance.get('ClientToken')!=ident or tags.get('gryvia:command')!=ident
                or tags.get('gryvia:managed')!='true' or instance.get('ImageId')!=offer['image']
                or instance.get('InstanceType')!=offer['instance_type'] or instance.get('SubnetId')!=offer['subnet']
                or (instance.get('InstanceLifecycle')=='spot')!=offer['spot']):
            raise AdapterError('EC2 allocation identity mismatch')
        self._identity(instance['InstanceId'])

    def _probe(self,command,instance,action):
        data=dict(command,instance=self._identity(instance['InstanceId']),
                  ec2_instance=instance['InstanceId'],aws_account=self.account,aws_region=self.region,
                  expected_cluster=self.cluster,expected_pool=self._identity(instance['InstanceId']),probe_action=action)
        result=self.probe.reconcile(data)
        if result.get('command_id')!=command['command_id'] or result.get('instance')!=data['instance']:
            raise AdapterError('probe identity mismatch')
        return result

    def _ready(self,command,instance):
        ident=instance['InstanceId']
        statuses=self.ec2.describe_instance_status(InstanceIds=[ident],IncludeAllInstances=True)['InstanceStatuses']
        if (len(statuses)!=1 or statuses[0]['InstanceId']!=ident
                or statuses[0]['InstanceStatus']['Status']!='ok' or statuses[0]['SystemStatus']['Status']!='ok'):
            return {'status':'pending'}
        receipt=self._probe(command,instance,'inventory')
        if receipt.get('status')=='pending':
            return {'status':'pending'}
        if receipt.get('status')=='allocated-unready':
            return {'status':'allocated-unready','instance':self._identity(ident)}
        if receipt.get('status')!='ready' or receipt.get('cluster')!=self.cluster or receipt.get('pool')!=self._identity(ident):
            raise AdapterError('invalid inventory receipt')
        for key in ('provider','region','resource','sku','count','memory'):
            if type(receipt.get(key)) is not type(command[key]) or receipt[key]!=command[key]:
                raise AdapterError('probe GPU shape mismatch')
        observed=integer(receipt['observed'],max(0,self.clock()-30),self.clock())
        datasets=receipt.get('datasets')
        if (receipt.get('exclusive') is not True or not isinstance(datasets,list)
                or not all(isinstance(d,str) for d in datasets)
                or not set(command['offer_datasets']).issubset(datasets)):
            raise AdapterError('probe did not verify inventory')
        return dict(status='ready',instance=self._identity(ident),cluster=self.cluster,
                    pool=self._identity(ident),observed=observed,exclusive=True,datasets=datasets,
                    **{k:command[k] for k in ('provider','region','resource','sku','count','memory')},
                    **{k:receipt[k] for k in ('node','node_uid','provider_id') if k in receipt})

    def reconcile(self,command):
        tenant,ident=label(command['tenant']),label(command['id'])
        source_token=token(tenant,ident)
        action=command['action']
        expected=hashlib.sha256(canonical([tenant,ident,action]).encode()).hexdigest()
        if action not in ('provision','checkpoint-and-drain','terminate') or command['command_id']!=expected:
            raise AdapterError('command identity mismatch')
        offer=self._offer(command)
        spec=self._spec(command,offer,source_token)
        record_spec=dict(launch=spec,cluster=self.cluster,ledger_region=self.ledger_region,offer=offer)
        row=self._row(source_token)
        if row and (row['account'],row['region'],row['spec'])!=(self.account,self.region,canonical(record_spec)):
            raise AdapterError('immutable launch configuration mismatch')
        instance=self._lookup(source_token,offer)
        if instance and not row:
            row=self._row(source_token)
            if not row or (row['account'],row['region'],row['spec'])!=(self.account,self.region,canonical(record_spec)):
                raise AdapterError('untracked EC2 allocation; operator reconciliation required')
        if instance:
            self._record(source_token,instance['InstanceId'])
        result={'status':'pending'}
        if action=='provision':
            if instance is None:
                if row and not row['attempted']:
                    result={'status':'absent','confirmed_no_allocation':True}
                elif row:
                    # One-shot POST: unknown outcomes require discovery,
                    # even after deadline or an eventually consistent 404.
                    pass
                elif command['allow_create'] is True and self.clock()<=command['create_by']:
                    self._check_type(offer)
                    if self.clock()<=command['create_by'] and self._claim(source_token,record_spec):
                        # Do not publish from RunInstances response: discovery
                        # and independent readiness must be observed later.
                        if self.clock()>command['create_by']:
                            return dict(command_id=expected,status='pending')
                        response=self.ec2.run_instances(**spec)
                        instances=response['Instances']
                        if len(instances)!=1:
                            raise AdapterError('unexpected EC2 launch count')
                        self._record(source_token,instances[0]['InstanceId'])
                else:
                    # No journal entry means no create was attempted by this
                    # adapter. A second worker must not race the deadline.
                    if self._close_unattempted(source_token,record_spec):
                        result={'status':'absent','confirmed_no_allocation':True}
            else:
                state=instance['State']['Name']
                if state=='running':
                    result=self._ready(command,instance)
                elif state in ('stopped','stopping','shutting-down','terminated'):
                    result={'status':'allocated-unready','instance':self._identity(instance['InstanceId'])}
        else:
            if not row or not row['instance'] or command['instance']!=self._identity(row['instance']):
                raise AdapterError('unverified lifecycle identity')
            if instance is None:
                # An absent listing is not a verified termination receipt.
                return dict(command_id=expected,status='pending')
            if instance['InstanceId']!=row['instance']:
                raise AdapterError('instance identity changed')
            state=instance['State']['Name']
            if action=='checkpoint-and-drain':
                receipt=self._probe(command,instance,'drain')
                if receipt.get('status')=='drained' and receipt.get('confirmed_no_workloads') is True:
                    result={'status':'drained','instance':command['instance'],'confirmed_no_workloads':True}
            elif state=='terminated':
                result={'status':'absent','instance':command['instance'],'confirmed_absent':True}
            elif state!='shutting-down':
                self.ec2.terminate_instances(InstanceIds=[instance['InstanceId']])
        return dict(command_id=expected,**result)

    def _ready_commands(self,bursting):
        with bursting.store.tx() as c:
            rows=c.execute("""SELECT b.*,o.provider,o.region,o.resource,o.sku,o.memory,o.rate,o.spot,
                o.datasets AS offer_datasets FROM burst_intent b JOIN burst_offer o ON o.id=b.offer
                WHERE b.state='ready' AND o.provider='aws' AND o.region=? ORDER BY b.tenant,b.id""",
                (self.ledger_region,)).fetchall()
            commands=[]
            for row in rows:
                if row['offer'] not in self.offers:
                    continue
                data=bursting._result(row)
                data.update(action='provision',command_id=token(row['tenant'],row['id']),
                            offer_datasets=json.loads(row['offer_datasets']))
                commands.append(data)
            return commands

    def scan(self,bursting):
        """Refresh only independently verified ready pools; fence explicit loss."""
        result={'refreshed':0,'draining':0,'unknown':0}
        for cmd in self._ready_commands(bursting):
            try:
                offer=self._offer(cmd)
                ident=cmd['command_id']
                row=self._row(ident)
                spec=dict(launch=self._spec(cmd,offer,ident),cluster=self.cluster,
                          ledger_region=self.ledger_region,offer=offer)
                if (not row or not row['instance'] or row['spec']!=canonical(spec)
                        or row['account']!=self.account or row['region']!=self.region
                        or cmd['instance']!=self._identity(row['instance'])
                        or cmd['cluster']!=self.cluster or cmd['pool']!=cmd['instance']):
                    raise AdapterError('inventory identity mismatch')
                instance=self._lookup(ident,offer)
                if not instance or instance['InstanceId']!=row['instance']:
                    result['unknown']+=1
                    continue
                if instance['State']['Name'] in ('stopped','stopping','shutting-down','terminated'):
                    bursting.drain(cmd['tenant'],cmd['id'],now=self.clock())
                    result['draining']+=1
                    continue
                if instance['State']['Name']!='running':
                    result['unknown']+=1
                    continue
                receipt=self._ready(cmd,instance)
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
                # Invalid/unavailable evidence must not refresh or publish a pool.
                result['unknown']+=1
        return result

    def spot_event(self,bursting,event):
        """Consume a trusted EventBridge delivery, never a public webhook."""
        now=self.clock()
        if (event.get('source')!='aws.ec2' or event.get('detail-type')!='EC2 Spot Instance Interruption Warning'
                or event.get('account')!=self.account or event.get('region')!=self.region):
            raise AdapterError('event scope mismatch')
        stamp=datetime.fromisoformat(event['time'].replace('Z','+00:00'))
        if stamp.tzinfo is None or not 0<=now-stamp.timestamp()<=300:
            raise AdapterError('stale or future interruption event')
        detail=event['detail']
        instance=detail['instance-id']
        if detail['instance-action'] not in ('terminate','stop','hibernate'):
            raise AdapterError('invalid interruption action')
        identity=self._identity(instance)
        with bursting.store.tx() as c:
            row=c.execute("""SELECT b.tenant,b.id,b.state,o.spot FROM burst_intent b JOIN burst_offer o ON b.offer=o.id
                WHERE b.instance=? AND o.provider='aws' AND o.region=?""",(identity,self.ledger_region)).fetchone()
        if not row or not row['spot'] or row['state'] not in ('ready','draining'):
            return {'draining':False}
        journal=self._row(token(row['tenant'],row['id']))
        if not journal or journal['instance']!=instance or journal['account']!=self.account or journal['region']!=self.region:
            raise AdapterError('event instance ownership unverified')
        # EventBridge's warning does not carry an authoritative exact deadline.
        incident='aws-spot-'+hashlib.sha256(canonical([self.account,self.region,instance,event['time'],detail['instance-action']]).encode()).hexdigest()
        incident=bursting.interrupt(row['tenant'],row['id'],incident=incident,observed=int(stamp.timestamp()),now=now)
        return {'draining':True,'incident':incident}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True)
    parser.add_argument('--journal',required=True)
    parser.add_argument('--capacity-db',help='ledger database for scan or event')
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--scan',action='store_true')
    modes.add_argument('--event',action='store_true')
    args=parser.parse_args()
    try:
        config=json.loads(Path(args.config).read_text())
        command=None if args.scan else json.loads(sys.stdin.read(65537))
        import boto3
        from botocore.config import Config
        # Do not retry ambiguous RunInstances requests in the SDK. Discovery
        # uses the durable client token on future worker iterations.
        settings=Config(connect_timeout=5,read_timeout=15,retries={'total_max_attempts':1})
        session=boto3.session.Session(region_name=config['aws_region'])
        account=session.client('sts',config=settings).get_caller_identity()['Account']
        ec2=session.client('ec2',config=settings)
        probe=ExecutableAdapter(config['probe_argv'],timeout=20)
        adapter=EC2Adapter(Capacity(Path(args.journal)),ec2,account,config,probe)
        if args.scan or args.event:
            if not args.capacity_db:
                raise ValueError('capacity DB required')
            bursting=Bursting(Capacity(Path(args.capacity_db)))
            result=adapter.scan(bursting) if args.scan else adapter.spot_event(bursting,command)
        else:
            result=adapter.reconcile(command)
        print(json.dumps(result))
    except Exception:
        # Never output credentials, provider response bodies or workload data.
        print('EC2 reconciliation failed; retry and inspect trusted provider logs',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

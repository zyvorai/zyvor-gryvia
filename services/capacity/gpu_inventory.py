"""Trusted host-side whole NVIDIA GPU inventory; stdout JSON only."""
import argparse
import csv
import hashlib
import io
import json
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

from federated import label
from gpu_probe import receipt_name
from runtime import DNS, NODE

UUID = re.compile(r'GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def parse_devices(raw):
    if len(raw)>65536:
        raise ValueError('oversized inventory')
    devices=[]
    seen=set()
    for row in csv.reader(io.StringIO(raw),skipinitialspace=True):
        if len(row)!=3:
            raise ValueError('invalid nvidia-smi row')
        uuid,name,memory=(x.strip() for x in row)
        if (not UUID.fullmatch(uuid) or uuid.lower() in seen or not name
                or not re.fullmatch(r'[1-9][0-9]{0,8}',memory)):
            raise ValueError('invalid physical GPU inventory')
        seen.add(uuid.lower())
        devices.append(dict(uuid='GPU-'+uuid[4:].lower(),name=name,memory_mib=int(memory)))
    if not devices:
        raise ValueError('no GPU detected')
    return devices


def collect(config,runner=subprocess.run,clock=time.time):
    identity=config['identity']
    for k in ('instance','cluster','pool','tenant','node_uid','cloud_uid'):
        label(identity[k])
    if not NODE.fullmatch(identity['node']) or not identity['provider_id'] or identity.get('exclusive') is not True:
        raise ValueError('trusted host identity required')
    if identity['instance']!=identity['pool']:
        raise ValueError('pool identity mismatch')
    result=runner(['/usr/bin/nvidia-smi','--query-gpu=uuid,name,memory.total','--format=csv,noheader,nounits'],
                  capture_output=True,text=True,check=True,timeout=10)
    devices=parse_devices(result.stdout)
    datasets=[]
    for name,entry in config.get('datasets',{}).items():
        label(name)
        path=Path(entry['path'])
        expected=entry['sha256']
        if not path.is_absolute() or not re.fullmatch(r'[a-f0-9]{64}',expected):
            raise ValueError('invalid dataset file specification')
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError('dataset must be a regular file')
        with path.open('rb') as f:
            digest=hashlib.file_digest(f,'sha256').hexdigest()
        if digest==expected:
            datasets.append(name)
    return dict(identity,devices=devices,datasets=sorted(datasets),observed=int(clock()))


def configmap(namespace,evidence):
    if not DNS.fullmatch(namespace):
        raise ValueError('invalid namespace')
    return {'apiVersion':'v1','kind':'ConfigMap',
            'metadata':{'namespace':namespace,'name':receipt_name(evidence['instance'])},
            'data':{'inventory.json':json.dumps(evidence,separators=(',',':'))}}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',required=True)
    p.add_argument('--configmap',action='store_true')
    args=p.parse_args()
    try:
        conf=json.loads(Path(args.config).read_text())
        evidence=collect(conf)
        print(json.dumps(configmap(conf['attestation_namespace'],evidence) if args.configmap else evidence))
    except Exception:
        print('host inventory collection failed',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""Read-only NVIDIA power and thermal telemetry from a GPU-enabled host or pod."""
import argparse
import csv
import json
import math
import subprocess
import time

FIELDS=["uuid","name","power.draw","power.limit","temperature.gpu","memory.used","memory.total","utilization.gpu"]
def parse(raw):
    devices=[]
    for row in csv.reader(raw.splitlines()):
        if len(row)!=len(FIELDS):
            raise ValueError("unexpected NVIDIA telemetry columns")
        values=dict(zip(FIELDS,(v.strip() for v in row)))
        for key in FIELDS[2:]:
            try:
                value=float(values[key])
                values[key]=value if math.isfinite(value) and value>=0 else None
            except ValueError:
                values[key]=None
        devices.append(values)
    if not devices:
        raise RuntimeError("no GPUs observed")
    return devices

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--samples",type=int,default=3)
    p.add_argument("--interval",type=float,default=2)
    a=p.parse_args()
    if not 2<=a.samples<=300 or not 1<=a.interval<=60:
        p.error("invalid sampling bounds")
    previous={}
    totals={}
    for i in range(a.samples):
        raw=subprocess.check_output(["nvidia-smi","--query-gpu="+",".join(FIELDS),"--format=csv,noheader,nounits"],text=True,timeout=15)
        t=time.monotonic()
        for d in parse(raw):
            uid=d["uuid"]
            watts=d["power.draw"]
            if uid in previous:
                pt,pw=previous[uid]
                if watts is not None and pw is not None and t-pt<=a.interval+15:
                    totals[uid]=totals.get(uid,0)+(t-pt)*(watts+pw)/2
            previous[uid]=(t,watts)
            print(json.dumps({"schema":"gryvia.power/v1","sample":i,"device":d,"observed_joules":totals.get(uid)}),flush=True)
        if i+1<a.samples:
            time.sleep(a.interval)

if __name__=="__main__":
    main()

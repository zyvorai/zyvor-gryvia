import argparse
import json
import os
import statistics
import tempfile
import time
from pathlib import Path
from cache_sqlite import SQLiteCache

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--entries",type=int,default=64)
    p.add_argument("--bytes",type=int,default=1048576)
    a=p.parse_args()
    if not 1<=a.entries<=4096 or not 1<=a.bytes<=67108864 or a.entries*a.bytes>536870912:p.error("benchmark exceeds limits")
    with tempfile.TemporaryDirectory() as directory:
        s=SQLiteCache(Path(directory)/"bench.db",a.entries*a.bytes,a.entries*a.bytes)
        try:
            ids=[]; writes=[]; reads=[]
            for _ in range(a.entries):
                data=os.urandom(a.bytes)
                t=time.perf_counter(); ids.append(s.put("bench",data)); writes.append(time.perf_counter()-t)
            for digest in ids:
                t=time.perf_counter(); data=s.get("bench",digest); reads.append(time.perf_counter()-t)
                if data is None:raise RuntimeError("unexpected miss")
            def stats(samples):
                return {"median_ms":statistics.median(samples)*1000,"p95_ms":sorted(samples)[(95*len(samples)+99)//100-1]*1000,"MiB_per_second":a.entries*a.bytes/1048576/sum(samples)}
            print(json.dumps({"entries":a.entries,"bytes_per_entry":a.bytes,"write":stats(writes),"read":stats(reads)},indent=2))
        finally:s.close()
if __name__=="__main__":main()

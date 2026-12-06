"""Run scaler using an externally supplied atomic metrics JSON file."""
import argparse
import json
import signal
from threading import Event
from cache_scale_loop import run
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--namespace",required=True);p.add_argument("--deployment",required=True)
    p.add_argument("--metrics-file",required=True);p.add_argument("--slots",type=int,required=True)
    p.add_argument("--minimum",type=int,default=1);p.add_argument("--maximum",type=int,default=64)
    a=p.parse_args()
    from kubernetes import client,config
    config.load_incluster_config()
    stop=Event()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:stop.set())
    def metrics():
        import time
        with open(a.metrics_file,"rb") as f:data=json.loads(f.read(4097))
        age=time.time()-data["timestamp"]
        if not 0<=age<=60:raise ValueError("stale metrics")
        return data
    run(client.AppsV1Api(),a.namespace,a.deployment,metrics,stop,slots=a.slots,minimum=a.minimum,maximum=a.maximum)
if __name__=="__main__":main()

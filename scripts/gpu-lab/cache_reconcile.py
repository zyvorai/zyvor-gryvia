"""Periodic repair for an explicitly supplied tenant inventory."""
import logging
from cache_repair import repair

def reconcile_once(cluster, inventory, *, limit=32, repair_fn=repair):
    if type(limit) is not int or not 1<=limit<=1024:
        raise ValueError("invalid reconciliation limit")
    results=[]
    for digest, peers in inventory:
        if len(results)>=limit:break
        try:
            results.append(repair_fn(cluster,digest,peers))
        except (OSError,ValueError):
            results.append({"digest":digest,"state":"error"})
    return results

def run(cluster, inventory_factory, stop, *, interval=60, limit=32, report=None):
    if not 1<=interval<=3600:raise ValueError("invalid interval")
    while not stop.is_set():
        try:
            results=reconcile_once(cluster,inventory_factory(),limit=limit)
            if report is not None:report(results)
        except (OSError,ValueError):
            logging.warning("cache reconciliation cycle failed")
        if stop.wait(interval):break

"""Continuous reconciliation with monotonic cooldown and bounded retry."""
import time
import logging
from cache_scale_controller import reconcile
def run(api,namespace,name,metrics,stop,*,slots,minimum=1,maximum=64,interval=15,cooldown=60):
    if not 1<=interval<=300 or not 0<=cooldown<=3600:raise ValueError("invalid interval")
    last=time.monotonic()-cooldown
    while not stop.is_set():
        try:
            result=reconcile(api,namespace,name,metrics(),slots=slots,minimum=minimum,maximum=maximum,elapsed=time.monotonic()-last,cooldown=cooldown)
            if result["changed"]:last=time.monotonic()
        except Exception:
            logging.exception("scaling reconciliation failed")
        stop.wait(interval)

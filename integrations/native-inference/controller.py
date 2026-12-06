"""Periodically reconcile a single trusted, namespace-scoped model configuration."""
import argparse
import json
import logging
import signal
import threading
from pathlib import Path
from reconcile import reconcile

def run(load, apply, stop, interval=30, max_backoff=300):
    if not 1 <= interval <= max_backoff <= 3600:
        raise ValueError("invalid reconciliation interval")
    delay=interval
    while not stop.is_set():
        try:
            apply(load())
            delay=interval
        except Exception:
            # Do not log configuration contents or credentials.
            logging.error("inference reconciliation failed")
            delay=min(max_backoff,delay*2)
        stop.wait(delay)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    parser.add_argument("--interval",type=int,default=30)
    args=parser.parse_args()
    stop=threading.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,lambda *_:stop.set())
    path=Path(args.config)
    run(lambda:json.loads(path.read_text()),reconcile,stop,args.interval)

if __name__=="__main__":
    main()

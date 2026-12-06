"""Reconcile trusted administrator configuration using server-side apply.
Requires kubectl and namespace-scoped credentials. No shell interpolation.
"""
import argparse
import json
import subprocess
from pathlib import Path
from render import render
from policy import network_policy

def reconcile(config, runner=subprocess.run):
    deployment, service = render(**config)
    name=config["name"]
    namespace=config["namespace"]
    for obj in (network_policy(name,namespace), deployment, service):
        runner(["kubectl","--namespace",namespace,"apply","--server-side","--field-manager=gryvia-inference","-f","-"],input=json.dumps(obj),text=True,check=True,timeout=60)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    args=parser.parse_args()
    reconcile(json.loads(Path(args.config).read_text()))

if __name__=="__main__":
    main()

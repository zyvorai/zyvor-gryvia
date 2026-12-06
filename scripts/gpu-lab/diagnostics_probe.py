#!/usr/bin/env python3
"""Read-only NVIDIA topology and diagnostic evidence; no reset or configuration."""
import argparse
import json
import shutil
import subprocess
import time

def collect(command, timeout=30):
    if not shutil.which(command[0]):
        return {"state":"unavailable","command":command}
    start=time.monotonic()
    try:
        p=subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"state":"timeout","command":command}
    except OSError as exc:
        return {"state":"failed","command":command,"error":str(exc)}
    return {"state":"observed" if p.returncode==0 and p.stdout.strip() else "failed",
            "command":command,"returncode":p.returncode,
            "elapsed_seconds":time.monotonic()-start,
            "stdout":p.stdout[-65536:],"stderr":p.stderr[-8192:]}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--dcgm",action="store_true",help="Explicitly run DCGM level-one diagnostics on a dedicated GPU node")
    a=p.parse_args()
    commands={
        "inventory":["nvidia-smi","-L"],
        "topology":["nvidia-smi","topo","-m"],
        "pcie":["nvidia-smi","--query-gpu=uuid,pci.bus_id,pcie.link.gen.current,pcie.link.width.current","--format=csv"],
        "ecc":["nvidia-smi","--query-gpu=uuid,ecc.errors.uncorrected.volatile.total","--format=csv"],
        "nvlink":["nvidia-smi","nvlink","--status"],
    }
    if a.dcgm:
        commands["dcgm"]=["dcgmi","diag","-r","1"]
    checks={name:collect(cmd,120 if name=="dcgm" else 30) for name,cmd in commands.items()}
    print(json.dumps({"schema":"gryvia.diagnostics/v1","checks":checks},allow_nan=False),flush=True)
    return 0 if all(checks[k]["state"]=="observed" for k in ("inventory","topology","pcie")) and (not a.dcgm or checks["dcgm"]["state"]=="observed") else 1

if __name__=="__main__":
    raise SystemExit(main())

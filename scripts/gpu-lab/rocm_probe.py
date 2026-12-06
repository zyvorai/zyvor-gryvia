"""Read-only ROCm runtime probe using rocminfo; no compute certification."""
import argparse
import json
import re
import subprocess
import sys

def parse(text):
    agents=[]
    current=None
    for line in text.splitlines():
        if re.fullmatch(r"\s*Agent\s+\d+\s*",line):
            if current is not None: agents.append(current)
            current={}
        elif current is not None:
            key,sep,value=line.strip().partition(":")
            if sep and key in ("Name","Uuid","Marketing Name","Device Type") and key not in current:
                current[key]=value.strip()
    if current is not None: agents.append(current)
    gpus=[]
    for agent in agents:
        if agent.get("Device Type")!="GPU": continue
        name=agent.get("Name","")
        if not re.fullmatch(r"gfx[0-9a-z]+",name): continue
        uuid=agent.get("Uuid")
        gpus.append({"architecture":name,"uuid":uuid if uuid and uuid!="GPU-XX" else None,"name":agent.get("Marketing Name")})
    return {"schema":"gryvia.rocm-probe/v1","gpu_agents":gpus,"compute_certified":False}

def probe(timeout=20):
    result=subprocess.run(["rocminfo"],capture_output=True,text=True,timeout=timeout,check=True)
    report=parse(result.stdout)
    if not report["gpu_agents"]: raise ValueError("no recognized ROCm GPU agents")
    return report

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        print(json.dumps(probe(),indent=2))
    except (OSError,subprocess.SubprocessError,ValueError) as exc:
        print(f"ROCm probe failed: {exc}",file=sys.stderr)
        sys.exit(1)

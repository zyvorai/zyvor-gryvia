#!/usr/bin/env python3
"""Read-only Linux sysfs accelerator and RDMA topology discovery."""
import json
import pathlib
import re
import argparse

VENDORS={"0x10de":"nvidia","0x1002":"amd","0x8086":"intel","0x1da3":"habana"}
BDF=re.compile(r"^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$")

def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return None

def numa(path):
    value=read(path/"numa_node")
    try:
        node=int(value)
        return node if node>=0 else None
    except (ValueError,TypeError):
        return None

def discover(root="/sys"):
    root=pathlib.Path(root)
    accelerators=[]
    rdma=[]
    for device in sorted((root/"bus/pci/devices").glob("*")):
        vendor=VENDORS.get(read(device/"vendor"))
        kind=read(device/"class") or ""
        if vendor and kind.startswith(("0x03","0x12")) and BDF.fullmatch(device.name):
            accelerators.append({"pci":device.name,"vendor":vendor,"numa":numa(device),
                                 "device_id":read(device/"device")})
    for interface in sorted((root/"class/infiniband").glob("*")):
        device=interface/"device"
        try:
            pci=device.resolve(strict=True).name
        except OSError:
            continue
        if BDF.fullmatch(pci):
            rdma.append({"name":interface.name,"pci":pci,"numa":numa(device)})
    return {"schema":"gryvia.topology/v1","accelerators":accelerators,"rdma":rdma}

def recommend(topology):
    return [{"gpu":gpu["pci"],"same_numa_rdma":sorted(nic["name"] for nic in topology["rdma"]
             if gpu["numa"] is not None and nic["numa"]==gpu["numa"])}
            for gpu in topology["accelerators"]]

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sysfs",default="/sys")
    args=parser.parse_args()
    result=discover(args.sysfs)
    result["affinity"]=recommend(result)
    print(json.dumps(result,indent=2))

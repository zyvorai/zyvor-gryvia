"""Read-only Linux RDMA inventory; capability is not a transfer test."""
from pathlib import Path
import json

def read(path):
    try:return path.read_text().strip()
    except OSError:return None

def inventory(root="/sys"):
    root=Path(root)
    devices=[]
    for dev in sorted((root/"class/infiniband").glob("*")):
        ports=[]
        for port in sorted((dev/"ports").glob("*")):
            ports.append({"port":port.name,"state":read(port/"state"),"physical_state":read(port/"phys_state"),"link_layer":read(port/"link_layer"),"rate":read(port/"rate")})
        try:pci=(dev/"device").resolve(strict=True).name
        except OSError:pci=None
        devices.append({"name":dev.name,"pci":pci,"numa":read(dev/"device/numa_node"),"ports":ports})
    return {"devices":devices,"peer_memory_module":(root/"module/nvidia_peermem").exists(),"rdma_active":any((p["state"] or "").split(":")[0]=="4" for d in devices for p in d["ports"]),"transfer_verified":False}
if __name__=="__main__":print(json.dumps(inventory(),indent=2))

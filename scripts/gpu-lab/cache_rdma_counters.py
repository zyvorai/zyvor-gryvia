"""Read standard InfiniBand port counters; traffic is not proof of GPUDirect."""
from pathlib import Path
COUNTERS=("port_xmit_data","port_rcv_data","port_xmit_packets","port_rcv_packets","port_rcv_errors","port_xmit_discards")
def snapshot(root="/sys"):
    result={}
    for port in sorted(Path(root).glob("class/infiniband/*/ports/*")):
        row={}
        for name in COUNTERS:
            try:
                value=int((port/"counters"/name).read_text().strip())
                if value>=0:row[name]=value
            except (OSError,ValueError):pass
        result[port.parent.parent.name+"/"+port.name]=row
    return result
def delta(before,after):
    result={}
    for port in sorted(before.keys() & after.keys()):
        row={}
        for name in COUNTERS:
            a=before[port].get(name);b=after[port].get(name)
            if type(a) is int and type(b) is int and 0<=a<=b:
                row[name]=b-a
        result[port]=row
    return result
def summarize(before,after):
    ports=delta(before,after)
    return {"ports":ports,"tx_bytes":sum(r.get("port_xmit_data",0)*4 for r in ports.values()),"rx_bytes":sum(r.get("port_rcv_data",0)*4 for r in ports.values()),"direct_path_verified":False}

"""Offline DRA allocation audit. Shared allocations are reported, not assumed invalid."""
import argparse
import json

def audit(claims, slices):
    inventory={}
    for item in slices:
        spec=item["spec"]
        pool=spec["pool"]
        key=(spec["driver"],pool["name"])
        generation=pool["generation"]
        entry=inventory.get(key)
        if entry is None or generation>entry["generation"]:
            entry={"generation":generation,"expected":pool["resourceSliceCount"],"slices":set(),"devices":set()}
            inventory[key]=entry
        if generation!=entry["generation"]: continue
        name=item["metadata"]["name"]
        if name in entry["slices"] or pool["resourceSliceCount"]!=entry["expected"]:
            raise ValueError("inconsistent slice inventory")
        entry["slices"].add(name)
        for device in spec.get("devices",[]):
            if device["name"] in entry["devices"]: raise ValueError("duplicate device")
            entry["devices"].add(device["name"])
    findings=[]
    owners={}
    for claim in claims:
        meta=claim["metadata"]
        owner=meta["namespace"]+"/"+meta["name"]
        for allocation in claim.get("status",{}).get("allocation",{}).get("devices",{}).get("results",[]):
            key=(allocation["driver"],allocation["pool"])
            device=allocation["device"]
            entry=inventory.get(key)
            if entry is None or len(entry["slices"])!=entry["expected"]:
                findings.append({"claim":owner,"device":device,"state":"inventory_unknown"})
            elif device not in entry["devices"]:
                findings.append({"claim":owner,"device":device,"state":"device_missing"})
            owners.setdefault((*key,device),set()).add(owner)
    shared=[{"driver":k[0],"pool":k[1],"device":k[2],"claims":sorted(v)} for k,v in sorted(owners.items()) if len(v)>1]
    return {"findings":findings,"shared_devices":shared,"certified":False}

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("claims")
    p.add_argument("slices")
    a=p.parse_args()
    with open(a.claims) as c,open(a.slices) as s:
        print(json.dumps(audit(json.load(c)["items"],json.load(s)["items"]),indent=2))

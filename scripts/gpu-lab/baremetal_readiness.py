"""Read-only provisioning readiness policy; never installs or erases a host."""
import json
import argparse

def assess(host, requirements):
    findings=[]
    def require(ok,code):
        if not ok: findings.append(code)
    require(host.get("maintenance_approved") is True,"maintenance_not_approved")
    require(host.get("active_workloads")==0 and type(host.get("active_workloads")) is int,"workloads_unknown_or_active")
    require(host.get("inventory_verified") is True,"inventory_unverified")
    require(host.get("management_reachable") is True,"management_unreachable")
    require(host.get("secure_boot") is True or requirements.get("secure_boot") is False,"secure_boot_required")
    require(host.get("iommu") is True or requirements.get("iommu") is False,"iommu_required")
    for key in ("gpu_count","memory_mib","disk_free_mib"):
        minimum=requirements[key]
        if type(minimum) is not int or minimum<0: raise ValueError("invalid requirement")
        actual=host.get(key)
        require(type(actual) is int and actual>=minimum,key+"_insufficient_or_unknown")
    require(host.get("architecture") in requirements["architectures"],"unsupported_architecture")
    return {"ready_for_review":not findings,"findings":findings,"provisioned":False}

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("requirements")
    a=p.parse_args()
    with open(a.host) as h,open(a.requirements) as r:
        report=assess(json.load(h),json.load(r))
    print(json.dumps(report,indent=2))
    raise SystemExit(0 if report["ready_for_review"] else 2)

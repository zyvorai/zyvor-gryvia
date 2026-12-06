"""Select existing MIG slots; geometry must come from hardware inventory."""
def select(slots,profile,count):
    if type(count) is not int or not 1<=count<=128:raise ValueError("invalid count")
    eligible={s["id"] for s in slots if s["profile"]==profile and s.get("available") is True and s.get("healthy") is True}
    return sorted(eligible)[:count] if len(eligible)>=count else []
def reconfigure_allowed(device):
    return device.get("mig_supported") is True and device.get("drained") is True and device.get("active_contexts")==0 and device.get("approved") is True

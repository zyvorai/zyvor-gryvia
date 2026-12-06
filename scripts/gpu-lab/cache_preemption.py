"""Advisory victim selection; never evicts workloads itself."""
def victims(jobs,needed,priority):
    if type(needed) is not int or needed<0:raise ValueError("invalid capacity")
    if needed==0:return []
    eligible=[j for j in jobs if j["preemptible"] is True and j["priority"]<priority and type(j["gpus"]) is int and j["gpus"]>0]
    out=[];total=0
    for j in sorted(eligible,key=lambda j:(j["priority"],-j["gpus"],j["id"])):
        out.append(j["id"]);total+=j["gpus"]
        if total>=needed:return out
    return []

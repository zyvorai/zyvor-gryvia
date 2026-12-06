"""Select a GPU group within one fabric domain."""
def select(devices,count,min_memory):
    if type(count) is not int or count<=0 or type(min_memory) is not int or min_memory<0:raise ValueError("invalid request")
    groups={}
    for d in devices:
        if d.get("healthy") is True and d["free_memory"]>=min_memory and d.get("fabric"):
            groups.setdefault(d["fabric"],{})[d["id"]]=d["free_memory"]
    choices=[]
    for fabric,group in groups.items():
        if len(group)>=count:
            ids=sorted(group,key=lambda i:(-group[i],i))[:count]
            choices.append((-sum(group[i] for i in ids),fabric,ids))
    return min(choices)[2] if choices else []

"""Rank GPU/NIC affinity using discovered PCI ancestry and NUMA."""
def rank_nics(gpu,nics):
    def score(nic):
        same_numa=gpu.get("numa") not in (None,"-1",-1) and str(gpu.get("numa"))==str(nic.get("numa"))
        shared=0
        for a,b in zip(gpu.get("ancestry",[]),nic.get("ancestry",[])):
            if a!=b:break
            shared+=1
        return (not same_numa,-shared,nic["name"])
    return sorted((n for n in nics if n.get("active") is True),key=score)

def readiness(gpu,nics,peer_memory):
    ranked=rank_nics(gpu,nics)
    return {"preferred_nic":ranked[0]["name"] if ranked else None,"rdma_candidate":bool(ranked),"gpudirect_candidate":bool(ranked and peer_memory),"verified":False}

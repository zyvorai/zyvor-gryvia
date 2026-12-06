"""PyTorch allocator diagnostics; no live tensor relocation."""
def snapshot(device="cuda"):
    import torch
    s=torch.cuda.memory_stats(device)
    allocated=s.get("allocated_bytes.all.current",0)
    reserved=s.get("reserved_bytes.all.current",0)
    inactive=s.get("inactive_split_bytes.all.current",0)
    return {"allocated_bytes":allocated,"reserved_bytes":reserved,"inactive_split_bytes":inactive,"inactive_split_ratio":inactive/reserved if reserved else 0,"allocation_retries":s.get("num_alloc_retries",0),"ooms":s.get("num_ooms",0)}

def advise(stats,threshold=0.25):
    if not 0<threshold<=1:raise ValueError("invalid threshold")
    return {"review_allocator":stats["inactive_split_ratio"]>=threshold,"trim_idle_pool":stats["reserved_bytes"]>stats["allocated_bytes"],"live_relocation_supported":False}

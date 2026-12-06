"""Advisory recovery decisions with explicit checkpoint prerequisites."""
def decide(job,device):
    if device.get("healthy") is True:return "keep"
    if job.get("checkpoint_verified") is True and job.get("restart_safe") is True:return "restore_elsewhere"
    if job.get("restart_safe") is True:return "restart_elsewhere"
    return "operator_review"

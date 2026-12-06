"""Conservative evidence gate for hardware test reports."""
def evaluate(report):
    required=("gpu_roundtrip","remote_peer","payload_verified","rdma_counter_delta","direct_path_verified")
    missing=[k for k in required if report.get(k) is not True]
    return {"eligible_for_review":not missing,"missing":missing,"certified":False}

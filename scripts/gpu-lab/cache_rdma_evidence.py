"""Compare isolated benchmark traffic with expected payload volume."""
def assess(report,expected_bytes,minimum_fraction=.8):
    if type(expected_bytes) is not int or expected_bytes<=0 or not 0<minimum_fraction<=1:raise ValueError("invalid expectation")
    tx=report.get("tx_bytes",0);rx=report.get("rx_bytes",0)
    if any(type(v) is not int or v<0 for v in (tx,rx)):raise ValueError("invalid counters")
    return {"tx_fraction":tx/expected_bytes,"rx_fraction":rx/expected_bytes,"traffic_consistent":min(tx,rx)>=expected_bytes*minimum_fraction,"direct_path_verified":False}

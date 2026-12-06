#!/usr/bin/env python3
"""Offline GPU passport diagnostics; never changes hardware."""
import argparse
import json
import math
import re
import sys

def diagnose(document, temperature_limit=85):
    if document.get("schema") != "gryvia.gpu-passport/v1":
        raise ValueError("unsupported passport schema")
    if not math.isfinite(temperature_limit) or not 0 < temperature_limit <= 120:
        raise ValueError("invalid temperature threshold")
    devices = document["devices"]
    if not isinstance(devices, list) or not devices:
        raise ValueError("missing devices")
    findings = []
    seen = set()
    for device in devices:
        uuid = device["uuid"]
        if uuid in seen:
            raise ValueError("duplicate UUID")
        seen.add(uuid)
        for field, limit, code in (
            ("temperature.gpu", temperature_limit, "HIGH_TEMPERATURE"),
            ("ecc.errors.uncorrected.volatile.total", 0, "UNCORRECTED_ECC"),
        ):
            value = device.get(field)
            if value is None:
                findings.append({"uuid": uuid, "code": code, "state": "unknown"})
            elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("invalid telemetry")
            elif value > limit:
                findings.append({"uuid": uuid, "code": code, "state": "review", "value": value})
    return {"schema": "gryvia.gpu-doctor/v1", "findings": findings,
            "certified": False, "devices_checked": len(seen)}

def pci_domain_bus(address):
    match = re.fullmatch(r"([0-9a-fA-F]{4,8}):([0-9a-fA-F]{2}):[0-9a-fA-F]{2}\.[0-7]", address)
    if not match:
        raise ValueError("invalid PCI address")
    return tuple(int(part, 16) for part in match.groups())

def affinity_candidates(gpu_address, nic_addresses):
    """Same-bus hints only; not proof of shared root complex or RDMA support."""
    gpu = pci_domain_bus(gpu_address)
    return sorted(nic for nic in set(nic_addresses) if pci_domain_bus(nic) == gpu)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("passport")
    parser.add_argument("--temperature-limit", type=float, default=85)
    args = parser.parse_args()
    try:
        with open(args.passport, encoding="utf-8") as stream:
            report = diagnose(json.load(stream), args.temperature_limit)
        print(json.dumps(report, indent=2, allow_nan=False))
        return 2 if any(f["state"] == "review" for f in report["findings"]) else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"diagnostics failed: {exc}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    sys.exit(main())

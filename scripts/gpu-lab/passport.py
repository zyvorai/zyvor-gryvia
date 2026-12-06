#!/usr/bin/env python3
"""Collect physical NVIDIA GPU inventory without changing device state."""
import argparse
import csv
import datetime
import json
import subprocess
import sys

FIELDS = ("uuid", "name", "pci.bus_id", "driver_version", "memory.total",
          "temperature.gpu", "power.draw", "ecc.errors.uncorrected.volatile.total")

def parse(raw):
    devices = []
    seen = set()
    for row in csv.reader(raw.splitlines(), skipinitialspace=True):
        if len(row) != len(FIELDS):
            raise ValueError("unexpected GPU inventory column count")
        record = dict(zip(FIELDS, (v.strip() for v in row)))
        uuid = record["uuid"]
        if not uuid.startswith("GPU-") or uuid in seen:
            raise ValueError("invalid or duplicate physical GPU UUID")
        seen.add(uuid)
        for field in FIELDS[4:]:
            value = record[field]
            try:
                number = float(value)
                if not __import__("math").isfinite(number) or number < 0:
                    raise ValueError()
                record[field] = number
            except ValueError:
                record[field] = None
        ecc = record[FIELDS[-1]]
        record["memory_health"] = ("unknown" if ecc is None else
                                   "review" if ecc > 0 else "no_uncorrected_errors_reported")
        devices.append(record)
    if not devices:
        raise ValueError("no physical GPUs reported")
    return sorted(devices, key=lambda d: d["uuid"])

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=" + ",".join(FIELDS),
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=30, check=True)
        devices = parse(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"GPU inventory failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"schema": "gryvia.gpu-passport/v1",
                      "observed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      "certified": False, "devices": devices}, indent=2, allow_nan=False))
    return 0

if __name__ == "__main__":
    sys.exit(main())

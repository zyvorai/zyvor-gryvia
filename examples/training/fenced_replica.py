# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0
"""Immutable verified checkpoint backups and externally fenced DR restore.

No mutable "latest" object, remote commands, or automatic source-failure
inference. The supervisor selects a manifest by digest and attests the source
has been permanently fenced before a new store can publish the imported state.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlparse

from fenced_checkpoint import (
    CheckpointStore, FenceError, IntegrityError, MAX_METADATA, MAX_RANKS,
    _atomic, _digest, _directory, _id, _int, _json, _open_regular,
    _sync_dir, _timestamp,
)

MAX_OBJECT = 4 * 1024**3


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _key(kind, digest):
    if kind not in ("blobs", "manifests"):
        raise ValueError("invalid backup object kind")
    return kind + "/" + _digest(digest)


def _check_stream(stream, size, digest, output=None):
    remaining, h = size, hashlib.sha256()
    while remaining:
        data = stream.read(min(1024 * 1024, remaining))
        if not data:
            raise IntegrityError("backup object truncated")
        remaining -= len(data)
        h.update(data)
        if output is not None:
            output.write(data)
    if stream.read(1) or h.hexdigest() != digest:
        raise IntegrityError("backup object size or SHA256 mismatch")


class FileArchive:
    """Immutable local or mounted archive; atomic create without overwriting."""

    def __init__(self, root):
        self.root = Path(root).absolute()
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise IntegrityError("invalid archive root")
        self.root = self.root.resolve()

    def _path(self, key):
        kind, digest = key.split("/")
        _key(kind, digest)
        return _directory(self.root / kind) / digest

    def open(self, key):
        return _open_regular(self._path(key))

    def put(self, key, stream, size, digest):
        dest = self._path(key)
        fd, tmp = tempfile.mkstemp(prefix=".object-", dir=dest.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                _check_stream(stream, size, digest, output)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(tmp, dest, follow_symlinks=False)
                _sync_dir(dest.parent)
            except FileExistsError:
                pass
        finally:
            Path(tmp).unlink(missing_ok=True)
        with self.open(key) as existing:
            _check_stream(existing, size, digest)


class S3Archive:
    """S3-compatible conditional writes. No blind overwrite fallback."""

    def __init__(self, bucket, prefix="", client=None):
        if not bucket or any(p in (".", "..") for p in prefix.split("/")):
            raise ValueError("invalid S3 location")
        if client is None:
            import boto3
            client = boto3.client("s3", endpoint_url=os.environ.get("AWS_ENDPOINT_URL") or None)
        self.client, self.bucket, self.prefix = client, bucket, prefix.strip("/")

    def _path(self, key):
        kind, digest = key.split("/")
        _key(kind, digest)
        return "/".join(p for p in (self.prefix, key) if p)

    def open(self, key):
        return self.client.get_object(Bucket=self.bucket, Key=self._path(key))["Body"]

    def put(self, key, stream, size, digest):
        # S3 conditional PUT requires a compatible server/SDK. HTTP 412 means
        # an object already exists; its bytes must match. Other errors fail.
        try:
            self.client.put_object(Bucket=self.bucket, Key=self._path(key), Body=stream,
                                   ContentLength=size, IfNoneMatch="*")
        except Exception as exc:
            response = getattr(exc, "response", {})
            if response.get("ResponseMetadata", {}).get("HTTPStatusCode") != 412:
                raise
        with self.open(key) as existing:
            _check_stream(existing, size, digest)


def archive_for(uri):
    u = urlparse(uri)
    if u.query or u.fragment:
        raise ValueError("archive URI must not contain query or fragment")
    if u.scheme == "file" and not u.netloc and u.path.startswith("/"):
        return FileArchive(u.path)
    if u.scheme == "s3" and u.netloc:
        return S3Archive(u.netloc, u.path.strip("/"))
    raise ValueError("expected file:///absolute/path or s3://bucket/prefix")


def _separate(store, archive):
    if isinstance(archive, FileArchive) and (store.root == archive.root or
            store.root in archive.root.parents or archive.root in store.root.parents):
        raise FenceError("checkpoint and archive roots must not overlap")


def backup(store, archive):
    """Publish one verified commit; manifest object is written strictly last."""
    _separate(store, archive)
    with store._lock():
        state = store._state()
        ref = state["latest"]
        if ref is None:
            raise FenceError("no committed checkpoint")
        record = store._verify(ref)
        # Old protocol records without a trustworthy commit timestamp cannot
        # silently qualify for RPO. Commit a new step before backing up.
        _timestamp(record.get("committedAt"))
        directory = store._step(ref["generation"], ref["step"])
        for entry in record["ranks"]:
            size = _int(entry["bytes"], "object bytes", 1, MAX_OBJECT)
            with _open_regular(directory / ("rank-%d.bin" % entry["rank"])) as stream:
                archive.put(_key("blobs", entry["sha256"]), stream, size, entry["sha256"])
        manifest = dict(version=1, sourceStoreID=store.store_id,
                        sourceGeneration=state["generation"], checkpoint=dict(ref),
                        record=record)
        data = _json(manifest)
        if len(data) > MAX_METADATA:
            raise IntegrityError("backup manifest exceeds limit")
        ident = _sha(data)
        archive.put(_key("manifests", ident), io.BytesIO(data), len(data), ident)
        return ident


def read_manifest(archive, ident):
    with archive.open(_key("manifests", ident)) as stream:
        data = stream.read(MAX_METADATA + 1)
    if len(data) > MAX_METADATA or _sha(data) != ident:
        raise IntegrityError("backup manifest digest mismatch")
    try:
        m = json.loads(data)
        if not isinstance(m, dict) or type(m.get("version")) is not int or m["version"] != 1:
            raise IntegrityError("unsupported backup manifest")
        _id(m["sourceStoreID"])
        generation = _int(m["sourceGeneration"], "source generation", 1)
        ref, record = m["checkpoint"], m["record"]
        if _sha(_json(record)) != _digest(ref["sha256"]):
            raise IntegrityError("commit digest mismatch")
        step = _int(ref["step"], "step")
        gen = _int(ref["generation"], "commit generation", 1, generation)
        if (type(record.get("version")) is not int or record["version"] != 1 or
                type(record.get("step")) is not int or record["step"] != step or
                type(record.get("generation")) is not int or record["generation"] != gen):
            raise IntegrityError("commit identity mismatch")
        identity = record["identity"]
        if set(identity) != {"jobUID", "modelDigest", "datasetDigest"}:
            raise IntegrityError("missing immutable job identity")
        _id(identity["jobUID"])
        _digest(identity["modelDigest"])
        _digest(identity["datasetDigest"])
        _timestamp(record["committedAt"])
        world = _int(record["worldSize"], "world size", 1, MAX_RANKS)
        if not isinstance(record["ranks"], list) or len(record["ranks"]) != world:
            raise IntegrityError("missing rank entries")
        for rank, entry in enumerate(record["ranks"]):
            if type(entry.get("rank")) is not int or entry["rank"] != rank:
                raise IntegrityError("rank identity mismatch")
            _int(entry["bytes"], "object bytes", 1, MAX_OBJECT)
            _digest(entry["sha256"])
        return m
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise IntegrityError("malformed backup manifest") from exc


def verify(archive, ident):
    """Stream every object; missing/corrupt blobs cannot qualify for recovery."""
    m = read_manifest(archive, ident)
    for entry in m["record"]["ranks"]:
        with archive.open(_key("blobs", entry["sha256"])) as stream:
            _check_stream(stream, entry["bytes"], entry["sha256"])
    return m


def recovery_report(manifest, incident_time, rpo_seconds, transfer_bytes_per_second,
                    startup_seconds, rto_seconds, now=None):
    """RPO at incident time and projected RTO, never a measured SLA."""
    now = now or datetime.now(timezone.utc)
    incident = _timestamp(incident_time)
    commit = _timestamp(manifest["record"]["committedAt"])
    _int(rpo_seconds, "RPO", 0, 86400*30)
    _int(rto_seconds, "RTO", 1, 86400*30)
    _int(transfer_bytes_per_second, "transfer bytes per second", 1, 10**12)
    _int(startup_seconds, "startup seconds", 0, 86400*30)
    if not commit <= incident <= now:
        raise IntegrityError("commit, incident and current times are inconsistent")
    total = sum(e["bytes"] for e in manifest["record"]["ranks"])
    age = (incident - commit).total_seconds()
    elapsed = (now - incident).total_seconds()
    estimate = elapsed + total / transfer_bytes_per_second + startup_seconds
    return dict(checkpointStep=manifest["checkpoint"]["step"], bytes=total,
                dataLossWindowSeconds=age, rpoSeconds=rpo_seconds, rpoMet=age <= rpo_seconds,
                projectedRecoverySeconds=estimate, rtoSeconds=rto_seconds, projectedRtoMet=estimate <= rto_seconds,
                basis="verified commit timestamp and caller-supplied transfer/startup estimate")


def restore(store, archive, ident, approval, now=None):
    """Install an inactive verified recovery point after explicit source-fence approval.

    The approval is a trusted supervisor attestation, not independent proof
    of hardware/network fencing. No approval supplied by a tenant is trusted.
    """
    _separate(store, archive)
    now = now or datetime.now(timezone.utc)
    m = read_manifest(archive, ident)
    record, ref = m["record"], m["checkpoint"]
    if record["identity"] != store.identity:
        raise FenceError("manifest belongs to another job")
    if (approval.get("manifestSHA256") != ident or approval.get("sourceStoreID") != m["sourceStoreID"] or
            approval.get("destinationStoreID") != store.store_id or store.store_id == m["sourceStoreID"] or
            approval.get("sourcePermanentlyFenced") is not True):
        raise FenceError("missing or mismatched source fence approval")
    fence_reference = _id(approval.get("fenceReference"))
    generation = _int(approval.get("sourceFencedGeneration"), "fenced generation", m["sourceGeneration"])
    incident = _timestamp(approval.get("incidentAt"))
    fenced = _timestamp(approval.get("fencedAt"))
    approved = _timestamp(approval.get("approvedAt"))
    commit = _timestamp(record["committedAt"])
    age = _int(approval.get("rpoSeconds"), "RPO", 0, 86400*30)
    if not commit <= incident <= fenced <= approved <= now or (now-approved).total_seconds() > 3600:
        raise FenceError("source fence approval is stale or inconsistent")
    if (incident-commit).total_seconds() > age:
        raise FenceError("checkpoint violates recovery point objective")
    imported = dict(storeID=m["sourceStoreID"], checkpoint=ref, manifestSHA256=ident,
                    sourceFencedGeneration=generation, fenceReference=fence_reference)
    with store._lock():
        dest = store._state()
        if (dest["importedFrom"] == imported and dest["latest"] == ref and
                dest["generation"] == generation and dest["attempt"] is None):
            store._verify(ref)
            return ref
        if (dest["generation"] != 0 or dest["latest"] is not None or dest["attempt"] is not None or
                dest["sealedTo"] is not None or dest["importedFrom"] is not None):
            raise FenceError("destination is not a fresh inactive store")
        dstdir = store._step(ref["generation"], ref["step"], create=True)
        for e in record["ranks"]:
            _int(e["bytes"], "rank bytes", 1, store.max_rank_bytes)
            rank = e["rank"]
            fd, tmp = tempfile.mkstemp(prefix=".download-", dir=dstdir)
            try:
                with os.fdopen(fd, "wb") as output, archive.open(_key("blobs", e["sha256"])) as stream:
                    _check_stream(stream, e["bytes"], e["sha256"], output)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(tmp, dstdir / ("rank-%d.bin" % rank))
                _sync_dir(dstdir)
            finally:
                Path(tmp).unlink(missing_ok=True)
            _atomic(dstdir / ("rank-%d.json" % rank),
                    _json(dict(e, generation=ref["generation"], step=ref["step"], worldSize=record["worldSize"])))
        _atomic(dstdir / "COMMIT.json", _json(record))
        store._verify(ref)
        dest.update(generation=generation, latest=dict(ref), importedFrom=imported)
        store._write_state(dest)
        return ref


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("backup", "restore"):
        p = sub.add_parser(cmd)
        p.add_argument("--root", required=True)
        p.add_argument("--store-id", required=True)
        p.add_argument("--job-uid", required=True)
        p.add_argument("--model-digest", required=True)
        p.add_argument("--dataset-digest", required=True)
        if cmd == "restore":
            p.add_argument("--manifest", required=True)
            p.add_argument("--approval-file", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--manifest", required=True)
    p = sub.add_parser("report")
    p.add_argument("--manifest", required=True)
    p.add_argument("--incident-at", required=True)
    p.add_argument("--rpo-seconds", required=True, type=int)
    p.add_argument("--rto-seconds", required=True, type=int)
    p.add_argument("--transfer-bytes-per-second", required=True, type=int)
    p.add_argument("--startup-seconds", required=True, type=int)
    args = parser.parse_args()
    archive = archive_for(args.archive)
    if args.command == "verify":
        result = verify(archive, args.manifest)
    elif args.command == "report":
        result = recovery_report(verify(archive, args.manifest), args.incident_at, args.rpo_seconds,
                                 args.transfer_bytes_per_second, args.startup_seconds, args.rto_seconds)
    else:
        store = CheckpointStore(args.root, args.store_id, args.job_uid, args.model_digest, args.dataset_digest)
        if args.command == "backup":
            result = {"manifestSHA256": backup(store, archive)}
        else:
            with _open_regular(Path(args.approval_file)) as stream:
                data = stream.read(32769)
            if len(data) > 32768:
                raise IntegrityError("approval file too large")
            result = restore(store, archive, args.manifest, json.loads(data))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

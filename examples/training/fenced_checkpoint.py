# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0
"""Generation-fenced cooperative checkpoints on trusted POSIX shared storage.

The supervisor, not individual ranks, authorizes attempts with a CAS. All
publication, commit, restore and seal transitions share one persistent flock.
Opaque rank payloads are not reshardable. No GPU process memory is captured here.
"""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

MAX_METADATA = 8 * 1024 * 1024
MAX_RANKS = 1024
MAX_STEP = 2**63 - 1
DEFAULT_MAX_RANK_BYTES = 4 * 1024**3


class FenceError(RuntimeError):
    """A stale or incompatible training generation attempted an operation."""


class IntegrityError(ValueError):
    """A checkpoint or its control metadata failed structural/integrity checks."""


def _int(value, name, lo=0, hi=MAX_STEP):
    if type(value) is not int or not lo <= value <= hi:
        raise IntegrityError("invalid " + name)
    return value


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise IntegrityError("invalid SHA-256")
    return value


def _id(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        raise IntegrityError("invalid identifier")
    return value


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        raise IntegrityError("invalid UTC timestamp")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset().total_seconds() != 0:
            raise ValueError("not UTC")
        return result
    except (ValueError, OverflowError) as exc:
        raise IntegrityError("invalid UTC timestamp") from exc


def _identity(job_uid, model_digest, dataset_digest):
    return dict(jobUID=_id(job_uid), modelDigest=_digest(model_digest), datasetDigest=_digest(dataset_digest))


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _directory(path):
    try:
        path.mkdir(mode=0o700)
        # Persist each child directory entry before publishing a commit.
        _sync_dir(path.parent)
    except FileExistsError:
        pass
    if path.is_symlink() or not path.is_dir():
        raise IntegrityError("not a real directory: " + str(path))
    return path


def _atomic(path, data):
    fd, tmp = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _open_regular(path):
    # Nonblocking prevents a corrupt FIFO from hanging a supervisor.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise IntegrityError("not a regular checkpoint file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _read(path, limit=MAX_METADATA):
    with _open_regular(path) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise IntegrityError("metadata too large")
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise IntegrityError("invalid metadata JSON") from exc
    if not isinstance(value, dict):
        raise IntegrityError("invalid metadata object")
    return value


def _hash_file(path, limit, output=None):
    size, digest = 0, hashlib.sha256()
    with _open_regular(path) as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise IntegrityError("rank payload exceeds configured size limit")
            digest.update(chunk)
            if output is not None:
                output.write(chunk)
    return size, digest.hexdigest()


def _present(path):
    # An invalid symlink (including a dangling one) counts as existing.
    return path.exists() or path.is_symlink()


class CheckpointStore:
    """One private shared root per job identity and logical storage ID.

    All callers must use this protocol and the filesystem must honor flock,
    atomic rename and durable fsync across clients. A filesystem rogue writer
    can bypass the protocol: this is a concurrency fence, not authentication.
    """

    def __init__(self, root, store_id, job_uid, model_digest, dataset_digest,
                 max_rank_bytes=DEFAULT_MAX_RANK_BYTES):
        self.root = Path(root).absolute()
        self.store_id = _id(store_id)
        self.identity = _identity(job_uid, model_digest, dataset_digest)
        self.max_rank_bytes = _int(max_rank_bytes, "rank byte limit", 1, 1024**4)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise IntegrityError("invalid checkpoint root")
        self.root = self.root.resolve()

    @contextmanager
    def _lock(self):
        fd = os.open(self.root / ".fence.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise IntegrityError("invalid lock file")
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _write_state(self, state):
        _atomic(self.root / "STATE.json", _json(state))

    def _state(self):
        path = self.root / "STATE.json"
        if not _present(path):
            # Do not silently adopt a legacy, foreign or state-lost checkpoint.
            # The lock and unreferenced initial atomic-write temp files are safe.
            if any(p.name != ".fence.lock" and not p.name.startswith(".write-") for p in self.root.iterdir()):
                raise IntegrityError("nonempty checkpoint root has no fenced state")
            state = dict(version=1, identity=self.identity, storeID=self.store_id,
                         generation=0, attempt=None, worldSize=0, latest=None,
                         sealedTo=None, importedFrom=None)
            self._write_state(state)
            return state
        state = _read(path)
        if (type(state.get("version")) is not int or state["version"] != 1 or
                state.get("identity") != self.identity or state.get("storeID") != self.store_id):
            raise IntegrityError("checkpoint store identity mismatch")
        for key in ("generation", "attempt", "worldSize", "latest", "sealedTo", "importedFrom"):
            if key not in state:
                raise IntegrityError("incomplete checkpoint state")
        gen = _int(state["generation"], "generation")
        world = _int(state["worldSize"], "world size", 0, MAX_RANKS)
        if state["attempt"] is not None:
            _id(state["attempt"])
            if gen == 0 or world == 0:
                raise IntegrityError("invalid active attempt state")
        elif world != 0:
            raise IntegrityError("inactive attempt has world size")
        if state["latest"] is not None:
            ref = state["latest"]
            if not isinstance(ref, dict):
                raise IntegrityError("invalid commit reference")
            _int(ref.get("generation"), "committed generation", 1, gen)
            _int(ref.get("step"), "committed step")
            _digest(ref.get("sha256"))
        if state["sealedTo"] is not None:
            _id(state["sealedTo"])
            if state["latest"] is None:
                raise IntegrityError("sealed source lacks checkpoint")
        return state

    def status(self):
        """Return persisted control state; does not imply content verification."""
        with self._lock():
            return self._state()

    def begin(self, expected_generation, attempt, world_size):
        """Supervisor CAS; a replay of the last successful begin is idempotent."""
        expected_generation = _int(expected_generation, "expected generation")
        attempt, world_size = _id(attempt), _int(world_size, "world size", 1, MAX_RANKS)
        with self._lock():
            s = self._state()
            if s["sealedTo"] is not None:
                raise FenceError("source is sealed for handoff")
            if (s["generation"] == expected_generation + 1 and s["attempt"] == attempt
                    and s["worldSize"] == world_size):
                return s["generation"]
            if s["generation"] != expected_generation:
                raise FenceError("generation CAS failed")
            if s["attempt"] == attempt:
                raise FenceError("new attempt must use a fresh identifier")
            if s["latest"] is not None:
                record = self._verify(s["latest"])
                if record["worldSize"] != world_size:
                    raise FenceError("opaque checkpoint requires the original world size")
            s.update(generation=_int(expected_generation + 1, "generation"), attempt=attempt, worldSize=world_size)
            self._write_state(s)
            return s["generation"]

    def _active(self, generation, attempt):
        generation = _int(generation, "generation", 1)
        attempt = _id(attempt)
        s = self._state()
        if s["sealedTo"] is not None or (s["generation"], s["attempt"]) != (generation, attempt):
            raise FenceError("attempt has been superseded or sealed")
        return s

    def _step(self, gen, step, create=False):
        _int(gen, "generation", 1)
        _int(step, "step")
        path = self.root
        for part in ("generations", str(gen), "steps", str(step)):
            path = path / part
            if create:
                _directory(path)
            elif path.is_symlink() or not path.is_dir():
                raise IntegrityError("missing or invalid step directory")
        return path

    def _fresh_step(self, state, step):
        _int(step, "step")
        if state["latest"] is not None and step <= state["latest"]["step"]:
            raise FenceError("step must advance the committed checkpoint")

    def _rank_entry(self, directory, generation, step, rank, world, verify=True):
        entry = _read(directory / ("rank-%d.json" % rank))
        if (type(entry.get("rank")) is not int or entry["rank"] != rank or
                type(entry.get("generation")) is not int or entry["generation"] != generation or
                type(entry.get("step")) is not int or entry["step"] != step or
                type(entry.get("worldSize")) is not int or entry["worldSize"] != world):
            raise IntegrityError("rank metadata does not match generation, step or world")
        size = _int(entry.get("bytes"), "rank bytes", 1, self.max_rank_bytes)
        sha = _digest(entry.get("sha256"))
        if verify and _hash_file(directory / ("rank-%d.bin" % rank), self.max_rank_bytes) != (size, sha):
            raise IntegrityError("rank checksum mismatch")
        return dict(rank=rank, bytes=size, sha256=sha)

    def publish(self, generation, attempt, step, rank, payload):
        """Publish immutable rank bytes. Retrying identical bytes is harmless."""
        if not isinstance(payload, bytes) or not 1 <= len(payload) <= self.max_rank_bytes:
            raise IntegrityError("invalid payload size/type")
        with self._lock():
            s = self._active(generation, attempt)
            rank = _int(rank, "rank", 0, s["worldSize"]-1)
            _int(step, "step")
            sha = hashlib.sha256(payload).hexdigest()
            if s["latest"] and (s["latest"]["generation"], s["latest"]["step"]) == (generation, step):
                record = self._verify(s["latest"])
                entry = record["ranks"][rank]
                if (entry["bytes"], entry["sha256"]) != (len(payload), sha):
                    raise FenceError("committed rank differs from retry")
                return sha
            self._fresh_step(s, step)
            directory = self._step(generation, step, create=True)
            if _present(directory / "COMMIT.json"):
                # COMMIT may exist after an interrupted pointer write. It must
                # match this rank's already immutable publication.
                entry = self._rank_entry(directory, generation, step, rank, s["worldSize"])
                if (entry["bytes"], entry["sha256"]) != (len(payload), sha):
                    raise FenceError("committing rank differs from retry")
                return sha
            md = directory / ("rank-%d.json" % rank)
            if _present(md):
                existing = self._rank_entry(directory, generation, step, rank, s["worldSize"])
                if (existing["bytes"], existing["sha256"]) != (len(payload), sha):
                    raise FenceError("rank already published different bytes")
                return sha
            # If a crash occurred before the metadata publication, the orphan
            # blob is not a committed rank and can be replaced by this attempt.
            _atomic(directory / ("rank-%d.bin" % rank), payload)
            _atomic(md, _json(dict(generation=generation, step=step, rank=rank, worldSize=s["worldSize"],
                                   bytes=len(payload), sha256=sha)))
            return sha

    def _verify(self, ref):
        gen, step = ref["generation"], ref["step"]
        directory = self._step(gen, step)
        record = _read(directory / "COMMIT.json")
        if hashlib.sha256(_json(record)).hexdigest() != _digest(ref["sha256"]):
            raise IntegrityError("commit record checksum mismatch")
        if (type(record.get("version")) is not int or record["version"] != 1 or
                type(record.get("generation")) is not int or record["generation"] != gen or
                type(record.get("step")) is not int or record["step"] != step or
                record.get("identity") != self.identity):
            raise IntegrityError("commit identity mismatch")
        if "committedAt" in record:
            _timestamp(record["committedAt"])
        world = _int(record.get("worldSize"), "world size", 1, MAX_RANKS)
        entries = record.get("ranks")
        if not isinstance(entries, list) or len(entries) != world:
            raise IntegrityError("commit must contain every rank exactly once")
        for rank, expected in enumerate(entries):
            actual = self._rank_entry(directory, gen, step, rank, world)
            if (not isinstance(expected, dict) or type(expected.get("rank")) is not int or
                    type(expected.get("bytes")) is not int or expected != actual):
                raise IntegrityError("rank commit manifest mismatch")
        return record

    def commit(self, generation, attempt, step):
        """Rank 0/supervisor commits only complete, verified opaque rank payloads."""
        with self._lock():
            s = self._active(generation, attempt)
            _int(step, "step")
            if s["latest"] and (s["latest"]["generation"], s["latest"]["step"]) == (generation, step):
                self._verify(s["latest"])
                return dict(s["latest"])
            self._fresh_step(s, step)
            directory = self._step(generation, step)
            entries = [self._rank_entry(directory, generation, step, rank, s["worldSize"])
                       for rank in range(s["worldSize"])]
            record = dict(version=1, generation=generation, step=step, worldSize=s["worldSize"],
                          identity=self.identity, ranks=entries)
            path = directory / "COMMIT.json"
            # Commit may already be present after a crash between record and pointer.
            if _present(path):
                prior = _read(path)
                if "committedAt" in prior:
                    _timestamp(prior["committedAt"])
                    record["committedAt"] = prior["committedAt"]
                if prior != record:
                    raise IntegrityError("existing commit conflicts with verified ranks")
            else:
                record["committedAt"] = datetime.now(timezone.utc).isoformat()
                _atomic(path, _json(record))
            ref = dict(generation=generation, step=step, sha256=hashlib.sha256(_json(record)).hexdigest())
            s["latest"] = ref
            self._write_state(s)
            return dict(ref)

    def save_global(self, generation, attempt, step, rank, payload, timeout=120, poll=0.05):
        """All ranks publish; rank zero commits; every rank waits for the pointer."""
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 3600 or not 0 < poll <= timeout:
            raise ValueError("invalid checkpoint timeout")
        self.publish(generation, attempt, step, rank, payload)
        deadline = time.monotonic() + timeout
        while True:
            if rank == 0:
                try:
                    return self.commit(generation, attempt, step)
                except FileNotFoundError:
                    pass  # another rank has not published; any corruption fails closed
            else:
                with self._lock():
                    s = self._active(generation, attempt)
                    ref = s["latest"]
                    if ref and (ref["generation"], ref["step"]) == (generation, step):
                        self._verify(ref)
                        return dict(ref)
                    if ref and ref["step"] > step:
                        raise FenceError("checkpoint step was superseded")
            if time.monotonic() >= deadline:
                raise TimeoutError("not every rank committed before timeout")
            time.sleep(min(poll, max(0, deadline-time.monotonic())))

    def verify_latest(self):
        with self._lock():
            state = self._state()
            if state["latest"] is None:
                return None
            record = self._verify(state["latest"])
            return dict(state["latest"], worldSize=record["worldSize"], identity=self.identity,
                        integrityVerified=True, reshardable=False)

    def restore(self, generation, attempt, rank):
        """Verify every rank before returning this rank's latest payload and step."""
        with self._lock():
            state = self._active(generation, attempt)
            rank = _int(rank, "rank", 0, state["worldSize"]-1)
            ref = state["latest"]
            if ref is None:
                return None
            record = self._verify(ref)
            if record["worldSize"] != state["worldSize"]:
                raise FenceError("opaque payload cannot be resharded")
            path = self._step(ref["generation"], ref["step"]) / ("rank-%d.bin" % rank)
            with _open_regular(path) as stream:
                payload = stream.read(self.max_rank_bytes+1)
            expected = record["ranks"][rank]
            if len(payload) != expected["bytes"] or hashlib.sha256(payload).hexdigest() != expected["sha256"]:
                raise IntegrityError("rank changed during restore")
            return payload, ref["step"]

    def seal(self, generation, attempt, destination_id):
        """Permanently fence source publication after verifying its latest commit.

        This must be called by the supervisor after quiescing the trainer. There
        is no automatic unseal (which could allow two writers after a handoff).
        """
        destination_id = _id(destination_id)
        if destination_id == self.store_id:
            raise FenceError("destination must be a different storage ID")
        with self._lock():
            s = self._state()
            _int(generation, "generation", 1)
            _id(attempt)
            if (s["generation"], s["attempt"]) != (generation, attempt):
                raise FenceError("stale attempt cannot seal")
            if s["sealedTo"] not in (None, destination_id):
                raise FenceError("source is already sealed to another destination")
            ref = s["latest"]
            if ref is None or ref["generation"] != generation:
                raise FenceError("current generation must commit before handoff")
            self._verify(ref)
            s["sealedTo"] = destination_id
            self._write_state(s)
            return dict(ref)

    def transfer_to(self, target):
        """Copy a sealed commit to a fresh target with two ordered storage locks.

        Source remains sealed even on failure. Target publishes its pointer only
        after every copied byte verifies. A failed transfer can be retried at the
        same target; no source reactivation or competing target is supported.
        """
        if (not isinstance(target, CheckpointStore) or target.identity != self.identity or
                self.root == target.root or self.root in target.root.parents or target.root in self.root.parents):
            raise FenceError("incompatible or overlapping target")
        with ExitStack() as locks:
            for store in sorted((self, target), key=lambda item: str(item.root)):
                locks.enter_context(store._lock())
            source = self._state()
            if source["sealedTo"] != target.store_id:
                raise FenceError("source has not been sealed to this target")
            ref = source["latest"]
            record = self._verify(ref)
            dest = target._state()
            imported = dict(storeID=self.store_id, checkpoint=ref)
            if dest["importedFrom"] == imported and dest["latest"] == ref and dest["attempt"] is None:
                target._verify(ref)
                return dict(ref)  # response lost after successful pointer publication
            if (dest["generation"] != 0 or dest["attempt"] is not None or dest["latest"] is not None or
                    dest["sealedTo"] is not None or dest["importedFrom"] is not None):
                raise FenceError("target is not a fresh inactive store")
            srcdir = self._step(ref["generation"], ref["step"])
            dstdir = target._step(ref["generation"], ref["step"], create=True)
            for entry in record["ranks"]:
                rank = entry["rank"]
                fd, tmp = tempfile.mkstemp(prefix=".copy-", dir=dstdir)
                try:
                    with os.fdopen(fd, "wb") as output:
                        actual = _hash_file(srcdir / ("rank-%d.bin" % rank), target.max_rank_bytes, output)
                        if actual != (entry["bytes"], entry["sha256"]):
                            raise IntegrityError("source rank changed during copy")
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(tmp, dstdir / ("rank-%d.bin" % rank))
                    _sync_dir(dstdir)
                finally:
                    Path(tmp).unlink(missing_ok=True)
                _atomic(dstdir / ("rank-%d.json" % rank),
                        _json(dict(entry, generation=ref["generation"], step=ref["step"], worldSize=record["worldSize"])))
            _atomic(dstdir / "COMMIT.json", _json(record))
            target._verify(ref)
            # The imported generation is inactive. Explicit begin CAS is needed
            # before any trainer can restore or publish in the destination.
            dest.update(generation=source["generation"], latest=dict(ref), importedFrom=imported)
            target._write_state(dest)
            return dict(ref)


def main():
    parser = argparse.ArgumentParser(description="Fenced checkpoint supervisor for shared POSIX volumes")
    parser.add_argument("--root", required=True)
    parser.add_argument("--store-id", required=True)
    parser.add_argument("--job-uid", required=True)
    parser.add_argument("--model-digest", required=True)
    parser.add_argument("--dataset-digest", required=True)
    parser.add_argument("--max-rank-bytes", type=int, default=DEFAULT_MAX_RANK_BYTES)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("verify")
    begin = sub.add_parser("begin")
    begin.add_argument("--expected-generation", type=int, required=True)
    begin.add_argument("--attempt", required=True)
    begin.add_argument("--world-size", type=int, required=True)
    seal = sub.add_parser("seal")
    seal.add_argument("--generation", type=int, required=True)
    seal.add_argument("--attempt", required=True)
    seal.add_argument("--destination-id", required=True)
    transfer = sub.add_parser("transfer")
    transfer.add_argument("--destination-root", required=True)
    transfer.add_argument("--destination-id", required=True)
    args = parser.parse_args()
    store = CheckpointStore(args.root, args.store_id, args.job_uid, args.model_digest,
                            args.dataset_digest, args.max_rank_bytes)
    if args.command == "status":
        result = store.status()
    elif args.command == "verify":
        result = store.verify_latest()
    elif args.command == "begin":
        result = {"generation": store.begin(args.expected_generation, args.attempt, args.world_size)}
    elif args.command == "seal":
        result = store.seal(args.generation, args.attempt, args.destination_id)
    else:
        target = CheckpointStore(args.destination_root, args.destination_id, args.job_uid,
                                 args.model_digest, args.dataset_digest, args.max_rank_bytes)
        result = store.transfer_to(target)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

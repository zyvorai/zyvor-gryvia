# Copyright 2027 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fenced_checkpoint import CheckpointStore, FenceError, IntegrityError
from fenced_replica import FileArchive, S3Archive, backup, verify, restore, recovery_report

MODEL, DATASET = "a"*64, "b"*64


class Exists(Exception):
    response = {"ResponseMetadata": {"HTTPStatusCode": 412}}


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentLength, IfNoneMatch):
        assert IfNoneMatch == "*"
        key = (Bucket, Key)
        if key in self.objects:
            raise Exists()
        value = Body.read()
        assert len(value) == ContentLength
        self.objects[key] = value

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Bucket, Key])}


class ReplicaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.store("source")
        self.target = self.store("target")
        self.archive = FileArchive(self.base/"archive")
        self.source.begin(0, "a1", 2)
        self.source.publish(1, "a1", 4, 0, b"rank-zero")
        self.source.publish(1, "a1", 4, 1, b"rank-one")
        self.ref = self.source.commit(1, "a1", 4)
        self.ident = backup(self.source, self.archive)
        self.manifest = verify(self.archive, self.ident)
        commit = datetime.fromisoformat(self.manifest["record"]["committedAt"])
        self.now = commit + timedelta(seconds=60)
        self.approval = dict(manifestSHA256=self.ident, sourceStoreID="source", destinationStoreID="target",
                             sourcePermanentlyFenced=True, sourceFencedGeneration=3, fenceReference="incident-1-fence",
                             incidentAt=(commit+timedelta(seconds=10)).isoformat(),
                             fencedAt=(commit+timedelta(seconds=20)).isoformat(),
                             approvedAt=(commit+timedelta(seconds=30)).isoformat(), rpoSeconds=15)

    def store(self, name, **kwargs):
        return CheckpointStore(self.base/name, name, "job", MODEL, DATASET, **kwargs)

    def test_content_addressed_backup_is_idempotent(self):
        self.assertEqual(backup(self.source, self.archive), self.ident)
        self.assertEqual(len(list((self.base/"archive/blobs").iterdir())), 2)
        self.assertEqual(len(list((self.base/"archive/manifests").iterdir())), 1)
        self.assertEqual(self.manifest["checkpoint"], self.ref)

    def test_restore_requires_source_fence_approval_and_new_generation(self):
        self.assertEqual(restore(self.target, self.archive, self.ident, self.approval, self.now), self.ref)
        self.assertEqual(restore(self.target, self.archive, self.ident, self.approval, self.now), self.ref)
        self.assertEqual(self.target.status()["generation"], 3)
        self.assertIsNone(self.target.status()["attempt"])
        with self.assertRaises(FenceError):
            self.target.begin(1, "a2", 2)
        self.assertEqual(self.target.begin(3, "a4", 2), 4)
        self.assertEqual(self.target.restore(4, "a4", 1), (b"rank-one", 4))
        with self.assertRaises(FenceError):
            restore(self.target, self.archive, self.ident, self.approval, self.now)

    def test_rpo_and_wrong_approvals_fail_closed(self):
        for changed in ({"sourcePermanentlyFenced": False}, {"destinationStoreID": "other"},
                        {"sourceFencedGeneration": 0}, {"rpoSeconds": 5},
                        {"approvedAt": (self.now+timedelta(seconds=1)).isoformat()}):
            with self.assertRaises((FenceError, IntegrityError)):
                restore(self.target, self.archive, self.ident, dict(self.approval, **changed), self.now)
        self.assertIsNone(self.target.verify_latest())

    def test_corruption_blocks_restore_and_later_backup(self):
        digest = self.manifest["record"]["ranks"][1]["sha256"]
        (self.base/"archive/blobs"/digest).write_bytes(b"corrupt")
        with self.assertRaises(IntegrityError):
            verify(self.archive, self.ident)
        with self.assertRaises(IntegrityError):
            restore(self.target, self.archive, self.ident, self.approval, self.now)
        self.assertIsNone(self.target.verify_latest())
        with self.assertRaises(IntegrityError):
            backup(self.source, self.archive)
        self.assertEqual((self.base/"archive/blobs"/digest).read_bytes(), b"corrupt")

    def test_failed_state_publication_retry(self):
        self.target.status()
        with patch.object(self.target, "_write_state", side_effect=OSError("state write interrupted")):
            with self.assertRaises(OSError):
                restore(self.target, self.archive, self.ident, self.approval, self.now)
        self.assertIsNone(self.target.verify_latest())
        self.assertEqual(restore(self.target, self.archive, self.ident, self.approval, self.now), self.ref)

    def test_s3_conditional_backup_and_restore(self):
        client = FakeS3()
        archive = S3Archive("bucket", "job", client=client)
        self.assertEqual(backup(self.source, archive), self.ident)
        self.assertEqual(backup(self.source, archive), self.ident)
        self.assertEqual(len(client.objects), 3)
        self.assertEqual(verify(archive, self.ident), self.manifest)
        self.assertEqual(restore(self.target, archive, self.ident, self.approval, self.now), self.ref)

    def test_old_manifest_same_commit_timestamp_after_handoff(self):
        # The new backup's source changes but the checkpoint time must not.
        self.source.seal(1, "a1", "target")
        self.source.transfer_to(self.target)
        other = backup(self.target, self.archive)
        self.assertNotEqual(other, self.ident)
        self.assertEqual(verify(self.archive, other)["record"]["committedAt"],
                         self.manifest["record"]["committedAt"])

    def test_report_rpo_and_rto(self):
        r = recovery_report(self.manifest, self.approval["incidentAt"], 15, 1, 10, 100, now=self.now)
        self.assertTrue(r["rpoMet"])
        self.assertTrue(r["projectedRtoMet"])
        self.assertEqual(r["dataLossWindowSeconds"], 10)
        self.assertEqual(r["projectedRecoverySeconds"], 50+len(b"rank-zero")+len(b"rank-one")+10)
        with self.assertRaises(IntegrityError):
            recovery_report(self.manifest, self.approval["incidentAt"], 15, 0, 10, 100, now=self.now)

    def test_wrong_identity_rejected(self):
        other = CheckpointStore(self.base/"other", "target", "other-job", MODEL, DATASET)
        with self.assertRaises(FenceError):
            restore(other, self.archive, self.ident, self.approval, self.now)

    def test_no_manifest_after_incomplete_backup(self):
        archive = FileArchive(self.base/"incomplete")
        original = archive.put
        def fail(key, stream, size, digest):
            if key.startswith("manifests"):
                raise OSError("interrupted")
            original(key, stream, size, digest)
        with patch.object(archive, "put", side_effect=fail):
            with self.assertRaises(OSError):
                backup(self.source, archive)
        self.assertFalse((self.base/"incomplete/manifests").exists())
        self.assertEqual(backup(self.source, archive), self.ident)


if __name__ == "__main__":
    unittest.main()

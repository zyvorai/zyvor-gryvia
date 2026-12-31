# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fenced_checkpoint import CheckpointStore, FenceError, IntegrityError

MODEL, DATASET = "a"*64, "b"*64


def store(root, name="source", **kwargs):
    return CheckpointStore(root, name, "job-uid", MODEL, DATASET, **kwargs)


def compete(root, name, ready, start, result):
    s = store(root)
    ready.put(name)
    start.wait()
    try:
        result.put((name, s.begin(0, name, 2)))
    except FenceError:
        result.put((name, None))


class FencedCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "source"
        self.s = store(self.root)

    def committed(self, step=4):
        self.assertEqual(self.s.begin(0, "a1", 2), 1)
        self.s.publish(1, "a1", step, 0, b"rank zero")
        self.s.publish(1, "a1", step, 1, b"rank one")
        return self.s.commit(1, "a1", step)

    def test_cas_and_replay(self):
        self.assertEqual(self.s.begin(0, "a1", 2), 1)
        self.assertEqual(self.s.begin(0, "a1", 2), 1)
        with self.assertRaises(FenceError):
            self.s.begin(0, "a2", 2)
        with self.assertRaises(FenceError):
            self.s.begin(1, "a1", 2)
        self.assertEqual(self.s.begin(1, "a2", 2), 2)
        with self.assertRaises(FenceError):
            self.s.begin(0, "a1", 2)

    def test_concurrent_supervisor_cas(self):
        ctx = multiprocessing.get_context("fork")
        ready, result, start = ctx.Queue(), ctx.Queue(), ctx.Event()
        workers = [ctx.Process(target=compete, args=(self.root, name, ready, start, result))
                   for name in ("a1", "a2")]
        try:
            for w in workers:
                w.start()
            for _ in workers:
                ready.get(timeout=5)
            start.set()
            outcomes = [result.get(timeout=5) for _ in workers]
            self.assertEqual(sorted(g is not None for _, g in outcomes), [False, True])
            self.assertEqual(self.s.status()["generation"], 1)
        finally:
            for w in workers:
                w.join(timeout=2)
                if w.is_alive():
                    w.terminate()
                    w.join()

    def test_all_rank_commit_and_resume_in_new_attempt(self):
        ref = self.committed()
        self.assertEqual(self.s.verify_latest()["sha256"], ref["sha256"])
        self.assertEqual(self.s.begin(1, "a2", 2), 2)
        self.assertEqual(self.s.restore(2, "a2", 0), (b"rank zero", 4))
        self.assertEqual(self.s.restore(2, "a2", 1), (b"rank one", 4))
        with self.assertRaises(FenceError):
            self.s.restore(1, "a1", 0)
        with self.assertRaises(FenceError):
            self.s.publish(1, "a1", 5, 0, b"stale")
        with self.assertRaises(FenceError):
            self.s.commit(1, "a1", 5)
        with self.assertRaises(FenceError):
            self.s.publish(2, "a2", 4, 0, b"rollback")

    def test_world_size_change_rejected(self):
        self.committed()
        with self.assertRaises(FenceError):
            self.s.begin(1, "a2", 1)
        self.assertEqual(self.s.status()["generation"], 1)

    def test_no_commit_from_partial_or_mixed_epochs(self):
        ref = self.committed()
        self.s.publish(1, "a1", 5, 0, b"unfinished")
        with self.assertRaises(FileNotFoundError):
            self.s.commit(1, "a1", 5)
        self.assertEqual(self.s.verify_latest()["sha256"], ref["sha256"])
        self.s.begin(1, "a2", 2)
        self.s.publish(2, "a2", 5, 1, b"a2")
        with self.assertRaises(FileNotFoundError):
            self.s.commit(2, "a2", 5)
        self.assertEqual(self.s.restore(2, "a2", 0), (b"rank zero", 4))

    def test_immutable_rank_publication_and_retries(self):
        self.s.begin(0, "a1", 1)
        one = self.s.publish(1, "a1", 1, 0, b"same")
        self.assertEqual(self.s.publish(1, "a1", 1, 0, b"same"), one)
        with self.assertRaises(FenceError):
            self.s.publish(1, "a1", 1, 0, b"different")
        ref = self.s.commit(1, "a1", 1)
        self.assertEqual(self.s.save_global(1, "a1", 1, 0, b"same"), ref)
        with self.assertRaises(FenceError):
            self.s.publish(1, "a1", 1, 0, b"different")

    def test_parallel_save_global(self):
        self.s.begin(0, "a1", 2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(self.s.save_global, 1, "a1", 1, 0, b"0", 3)
            b = pool.submit(self.s.save_global, 1, "a1", 1, 1, b"1", 3)
            self.assertEqual(a.result(timeout=5), b.result(timeout=5))
        self.assertEqual(self.s.restore(1, "a1", 0), (b"0", 1))

    def test_global_timeout_does_not_publish(self):
        self.s.begin(0, "a1", 2)
        with self.assertRaises(TimeoutError):
            self.s.save_global(1, "a1", 1, 0, b"0", timeout=.02, poll=.005)
        self.assertIsNone(self.s.verify_latest())

    def test_crash_between_commit_record_and_pointer_recoverable(self):
        self.s.begin(0, "a1", 1)
        self.s.publish(1, "a1", 3, 0, b"0")
        with patch.object(self.s, "_write_state", side_effect=OSError("simulated power loss")):
            with self.assertRaises(OSError):
                self.s.commit(1, "a1", 3)
        self.assertIsNone(self.s.verify_latest())
        self.assertEqual(self.s.save_global(1, "a1", 3, 0, b"0")["step"], 3)

    def test_corruption_on_other_rank_blocks_restore_and_begin(self):
        self.committed()
        path = self.root / "generations/1/steps/4/rank-1.bin"
        path.write_bytes(b"corrupt")
        with self.assertRaises(IntegrityError):
            self.s.restore(1, "a1", 0)
        with self.assertRaises(IntegrityError):
            self.s.begin(1, "a2", 2)

    def test_identity_and_symlink_rejected(self):
        self.committed()
        other = CheckpointStore(self.root, "source", "other-job", MODEL, DATASET)
        with self.assertRaises(IntegrityError):
            other.status()
        path = self.root / "generations/1/steps/4/rank-1.bin"
        path.unlink()
        path.symlink_to(self.root / "generations/1/steps/4/rank-0.bin")
        with self.assertRaises(OSError):
            self.s.restore(1, "a1", 0)

    def test_legacy_root_cannot_be_adopted(self):
        (self.root / "COMMITTED").write_text(json.dumps({"step": 1}))
        with self.assertRaises(IntegrityError):
            self.s.status()

    def test_sealed_handoff_and_destination_recovery(self):
        ref = self.committed()
        target = store(Path(self.tmp.name)/"target", "target")
        with self.assertRaises(FenceError):
            self.s.transfer_to(target)
        self.assertEqual(self.s.seal(1, "a1", "target"), ref)
        self.assertEqual(self.s.seal(1, "a1", "target"), ref)
        with self.assertRaises(FenceError):
            self.s.begin(1, "a2", 2)
        with self.assertRaises(FenceError):
            self.s.publish(1, "a1", 5, 0, b"forbidden")
        with self.assertRaises(FenceError):
            self.s.seal(1, "a1", "elsewhere")
        self.assertEqual(self.s.transfer_to(target), ref)
        self.assertEqual(self.s.transfer_to(target), ref)
        self.assertEqual(target.verify_latest()["step"], 4)
        with self.assertRaises(FenceError):
            target.restore(1, "a1", 0)
        self.assertEqual(target.begin(1, "a2", 2), 2)
        self.assertEqual(target.restore(2, "a2", 1), (b"rank one", 4))
        with self.assertRaises(FenceError):
            self.s.transfer_to(target)

    def test_failed_copy_is_not_visible_and_retry_succeeds(self):
        self.committed()
        self.s.seal(1, "a1", "target")
        root = Path(self.tmp.name)/"target"
        small = store(root, "target", max_rank_bytes=2)
        with self.assertRaises(IntegrityError):
            self.s.transfer_to(small)
        self.assertIsNone(small.verify_latest())
        self.assertEqual(small.status()["generation"], 0)
        target = store(root, "target")
        self.assertEqual(self.s.transfer_to(target)["step"], 4)

    def test_wrong_or_occupied_target_rejected(self):
        self.committed()
        self.s.seal(1, "a1", "target")
        other = store(Path(self.tmp.name)/"other", "other")
        with self.assertRaises(FenceError):
            self.s.transfer_to(other)
        target = store(Path(self.tmp.name)/"target", "target")
        target.begin(0, "unrelated", 2)
        with self.assertRaises(FenceError):
            self.s.transfer_to(target)

    def test_abandoned_new_generation_cannot_seal_old_commit(self):
        self.committed()
        self.s.begin(1, "a2", 2)
        with self.assertRaises(FenceError):
            self.s.seal(2, "a2", "target")

    def test_wrong_rank_or_invalid_step(self):
        self.s.begin(0, "a1", 1)
        for step, rank in ((1, 1), (-1, 0), (True, 0), (1, True)):
            with self.assertRaises(IntegrityError):
                self.s.publish(1, "a1", step, rank, b"x")


if __name__ == "__main__":
    unittest.main()

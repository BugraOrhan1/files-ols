"""Choices made in worker processes: the same answer as in the app itself, and the app goes on without them."""

import pickle
import tempfile
import unittest
from pathlib import Path

from ols_platform.tuning import workers
from ols_platform.tuning.generate import GenerationRejected, generate
from ols_platform.tuning.package import PackageStore, build_package

from tuning_fixtures import make_pair


class SensibleWorkersTests(unittest.TestCase):
    def test_follows_memory_and_cores(self):
        self.assertEqual(workers.sensible_workers(96, 16), 3)
        self.assertEqual(workers.sensible_workers(48, 16), 2)
        self.assertEqual(workers.sensible_workers(32, 16), 0)   # a small PC works as before
        self.assertEqual(workers.sensible_workers(96, 4), 2)
        self.assertEqual(workers.sensible_workers(0, 16), 0)    # memory unknown: no workers


class ChoicePoolTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        self.pair = make_pair(1)
        self.store = PackageStore(root / "library")
        self.store.install(build_package([self.pair]))
        self.package = self.store.load_active()

    def tearDown(self):
        self.folder.cleanup()

    def test_without_workers_the_app_makes_it_itself(self):
        pool = workers.ChoicePool(self.store.root, 0)
        pool.start(self.package["package_id"])
        self.assertFalse(pool.ready(self.package["package_id"]))
        self.assertEqual(pool.make(b"x", "stage1", self.package["package_id"], None, {}, lambda: "zelf"), "zelf")

    def test_a_worker_gives_what_generate_gives(self):
        workers._init(str(self.store.root))  # what a worker does, run here
        options = {"test": True, "on_top": True, "tuned": False}
        answer = workers._make(self.pair.original, self.pair.profile, self.package["package_id"], None, options)
        own = generate(self.pair.original, self.pair.profile, self.package, None, **options)
        self.assertEqual(answer[0], "ok")
        self.assertEqual(answer[1].output, own.output)
        self.assertEqual(pickle.loads(pickle.dumps(answer))[1].output_sha256, own.output_sha256)
        refused = workers._make(b"\x00" * 4096, self.pair.profile, self.package["package_id"], None, options)
        self.assertEqual(refused[0], "no")
        self.assertIsInstance(GenerationRejected(*refused[1:]), GenerationRejected)
        self.assertEqual(workers._make(b"", "stage1", "andere-versie", None, options), ("stale",))

    def test_real_workers_answer_and_a_refusal_is_raised(self):
        pool = workers.ChoicePool(self.store.root, 2)
        try:
            pid = self.package["package_id"]
            pool.start(pid)
            import time

            deadline = time.time() + 90
            while not pool.ready(pid) and time.time() < deadline:
                time.sleep(0.2)
            self.assertTrue(pool.ready(pid))
            options = {"test": True, "on_top": True, "tuned": False}
            self.assertIsNotNone(pool.ahead(self.pair.original, self.pair.profile, pid, None, options))
            made = pool.make(self.pair.original, self.pair.profile, pid, None, options, lambda: self.fail("zelf"))
            self.assertEqual(made.output, self.pair.tuned)
            again = pool.make(self.pair.original, self.pair.profile, pid, None, options, lambda: self.fail("zelf"))
            self.assertIsNot(again, made)  # every asker its own copy
            with self.assertRaises(GenerationRejected):
                pool.make(b"\x00" * 4096, self.pair.profile, pid, None, options, lambda: self.fail("zelf"))
        finally:
            pool.stop()


if __name__ == "__main__":
    unittest.main()

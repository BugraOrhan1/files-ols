"""A stop for the working day is taken up again at the next start of the app; the user's own stop is final."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ols_platform.tuning import background


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def test_nothing_starts_without_the_promise(self):
        with mock.patch.object(background, "start_background") as start:
            self.assertFalse(background.resume_if_asked(self.root))
        start.assert_not_called()

    def test_a_stop_with_resume_starts_keep_practising_once(self):
        background.request_stop(self.root, resume=True)
        self.assertTrue((self.root / background.STOP_FILE).exists())
        with mock.patch.object(background, "start_background", return_value=True) as start:
            self.assertTrue(background.resume_if_asked(self.root))
            self.assertFalse(background.resume_if_asked(self.root))
        start.assert_called_once_with(self.root, "continuous")

    def test_the_stop_button_withdraws_the_promise(self):
        background.request_stop(self.root, resume=True)
        background.request_stop(self.root)
        with mock.patch.object(background, "start_background") as start:
            self.assertFalse(background.resume_if_asked(self.root))
        start.assert_not_called()

    def test_a_running_worker_is_left_alone(self):
        background.request_stop(self.root, resume=True)
        with mock.patch.object(background, "read_status", return_value={"running": True}), \
                mock.patch.object(background, "start_background") as start:
            self.assertFalse(background.resume_if_asked(self.root))
        start.assert_not_called()
        self.assertTrue((self.root / background.RESUME_FILE).exists())  # kept for the next start


if __name__ == "__main__":
    unittest.main()

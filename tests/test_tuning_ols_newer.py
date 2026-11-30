"""Newer WinOLS projects (format 859) have no version record: the version images
follow an area marker back to back up to the end of the file, the original first.
The app read them as 'geen versies' and learned nothing from them."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tuning_fixtures import Variant, make_original, make_stage1, metadata, write_native_project  # noqa: E402

from ols_platform.tuning.library import Library, load_pair  # noqa: E402
from ols_platform.tuning.ols_native import NativeOlsReader  # noqa: E402
from ols_platform.tuning.ols_versions import inspect_project, read_slot  # noqa: E402
from ols_platform.tuning.package import PackageStore  # noqa: E402


def pops(original: bytes) -> bytes:
    image = bytearray(original)
    image[0x6000:0x6040] = b"\xc4" * 0x40
    return bytes(image)


class NewerFormatTests(unittest.TestCase):
    def test_versions_are_read_from_the_image_area(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = make_original(3)
            path = Path(tmp) / "DELL_100009.ols"
            images = [original, make_stage1(original), pops(original)]
            write_native_project(path, images, [("Stage 1", "NOCS"), ("Pop & bang", "NOCS")], metadata(), newer=True)
            versions = inspect_project(path, NativeOlsReader())
            self.assertEqual(versions.issues, [])
            self.assertEqual([read_slot(path, s) for s in versions.slots], images)

    def test_library_learns_newer_projects_and_rereads_earlier_no_version_rejects(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "Default"
            folder.mkdir()
            variant = Variant(sw="SWNEW-0859")
            original = make_original(7, variant)
            write_native_project(folder / "nieuw.ols", [original, pops(original)], [("Pop & bang", "NOCS")],
                                 metadata(variant), newer=True)
            write_native_project(folder / "kapot.ols", [original, pops(original)], [("Pop & bang", "NOCS")],
                                 metadata(variant), newer=True)
            store = PackageStore(root / "store")
            library = Library(store)
            try:
                for name, message in (("nieuw.ols", '[{"reason": "geen versies"}]'), ("kapot.ols", "lezer: anders")):
                    st = (folder / name).stat()
                    # read by the previous version: rejected
                    library.db.execute(
                        "INSERT INTO files(path,source,size,mtime_ns,status,message,attempts,updated_at,scan_version)"
                        " VALUES(?,?,?,?,?,?,?,?,4)",
                        (str(folder / name), "Default", st.st_size, st.st_mtime_ns, "rejected", message, 1, "x"))
                library.db.commit()
                summary = library.scan({"Default": folder}, NativeOlsReader(), workers=1)
                stats = summary["sources"]["Default"]
                self.assertEqual(stats["skipped_unchanged"], 1)  # the other reject is not read again
                self.assertEqual(stats["confirmed_pairs"], 1)
                pair_id, profile = library.db.execute("SELECT pair_id, profile FROM pairs").fetchone()
                self.assertEqual(profile, "pop_bang")
                pair = load_pair(store.root, pair_id)
                self.assertEqual((pair.original, pair.tuned), (original, pops(original)))
            finally:
                library.close()


if __name__ == "__main__":
    unittest.main()

"""The bundled PyYAML (vendor/) must be the release vendor/README.md names,
copied unchanged: each file's sha256 matches the list there, and nothing is
added or missing."""
import hashlib
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(ROOT, "vendor")


def recorded_hashes():
    with open(os.path.join(VENDOR, "README.md")) as f:
        return dict((path, digest) for digest, path in
                    re.findall(r"^([0-9a-f]{64})  (yaml/\S+)$", f.read(), re.M))


class VendorTest(unittest.TestCase):
    def test_every_bundled_file_matches_its_recorded_hash(self):
        recorded = recorded_hashes()
        self.assertGreater(len(recorded), 10)
        on_disk = sorted(f"yaml/{name}" for name in os.listdir(os.path.join(VENDOR, "yaml"))
                         if name != "__pycache__")
        self.assertEqual(on_disk, sorted(recorded))
        for path, digest in recorded.items():
            with self.subTest(path), open(os.path.join(VENDOR, path), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest)

    def test_the_licence_is_bundled(self):
        with open(os.path.join(VENDOR, "yaml", "LICENSE")) as f:
            self.assertIn("Permission is hereby granted, free of charge", f.read())

    def test_the_version_matches_the_readme(self):
        with open(os.path.join(VENDOR, "yaml", "__init__.py")) as f:
            version = re.search(r"^__version__ = '([^']+)'", f.read(), re.M).group(1)
        with open(os.path.join(VENDOR, "README.md")) as f:
            self.assertIn(f"| PyYAML (`yaml/`) | {version} |", f.read())


if __name__ == "__main__":
    unittest.main()

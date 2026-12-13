"""Every third-party action that GitSwabbed uses, or that its examples and
installer write into a workflow, is pinned to a full commit SHA with a
comment naming the version, so a moved tag cannot change what runs."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = [
    "action.yml",
    "example-workflow.yml",
    "example-org-workflow.yml",
    "installer/gh-git-swabbed",
    ".github/workflows/ci.yml",
    ".github/workflows/split-installer.yml",
    ".github/workflows/benchmark.yml",
]
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^\s+#\s+v\d+\.\d+\.\d+\s*$")
# GitSwabbed itself: the examples name the published action by its tag,
# and the installer fills it in from $ACTION.
OWN = re.compile(r"^(Breakwell92/GitSwabbed(/list-repos)?@v1|\$ACTION|\./git-swabbed)$")


def uses_lines():
    for name in FILES:
        with open(os.path.join(ROOT, name)) as f:
            for number, line in enumerate(f, 1):
                match = USES.match(line)
                if match:
                    yield f"{name}:{number}", match.group(1), match.group(2)


class ActionPinTest(unittest.TestCase):
    def test_third_party_actions_are_pinned_by_sha_with_a_version(self):
        found = 0
        for where, ref, rest in uses_lines():
            if OWN.match(ref):
                continue
            found += 1
            with self.subTest(where=where):
                self.assertRegex(ref, PINNED)
                self.assertRegex(rest, VERSION_COMMENT)
        self.assertGreaterEqual(found, 5)

    def test_same_action_uses_the_same_pin_everywhere(self):
        pins = {}
        for where, ref, rest in uses_lines():
            if OWN.match(ref):
                continue
            action, sha = ref.split("@")
            pins.setdefault(action, set()).add((sha, rest.strip()))
        for action, versions in pins.items():
            with self.subTest(action=action):
                self.assertEqual(len(versions), 1, versions)

    def test_checkout_keeps_persist_credentials_false(self):
        for name in ["example-workflow.yml", "example-org-workflow.yml", "installer/gh-git-swabbed",
                     ".github/workflows/split-installer.yml"]:
            with open(os.path.join(ROOT, name)) as f:
                text = f.read()
            with self.subTest(name=name):
                after = text.split("uses: actions/checkout@", 1)[1].split("uses:", 1)[0]
                # A real setting line, not a comment that mentions it.
                self.assertRegex(after, re.compile(r"^\s+persist-credentials:\s*false\s*$", re.M))


if __name__ == "__main__":
    unittest.main()

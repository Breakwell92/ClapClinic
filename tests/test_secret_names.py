"""Every secret and variable name GitSwabbed suggests starts with SWAB_, so
it does not clash with one a repo or organisation already has (DEV-207).
The action never reads these names: workflows pass each secret to an input."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUGGESTING = ["README.md", "example-workflow.yml", "example-org-workflow.yml",
              "installer/gh-git-swabbed", "org-template/README.md",
              "org-template/.github/workflows/check-setup.yml"]
REFERENCE = re.compile(r"\b(secrets|vars)\.([A-Za-z_][A-Za-z0-9_]*)")
# secrets['NAME'] and vars["NAME"]
BRACKETED = re.compile(r"\b(secrets|vars)\[\s*['\"]([^'\"]+)['\"]\s*\]")
# Prose such as: add a `NAME` secret, the `NAME` variable, secret `NAME`
PROSE = re.compile(r"`([A-Z][A-Z0-9_]*)`\s+(?:repository\s+|organi[sz]ation\s+)?(secret|variable)s?\b"
                   r"|\b(secret|variable)s?\s+`([A-Z][A-Z0-9_]*)`")


def read(path):
    with open(os.path.join(ROOT, path)) as f:
        return f.read()


class SecretNameTest(unittest.TestCase):
    def test_every_suggested_secret_and_variable_starts_with_swab(self):
        found = 0
        for path in SUGGESTING:
            for kind, name in REFERENCE.findall(read(path)):
                found += 1
                with self.subTest(path=path, name=f"{kind}.{name}"):
                    self.assertTrue(name.startswith("SWAB_"))
        self.assertGreater(found, 20)  # the pattern still finds them

    def test_no_name_is_suggested_with_bracket_syntax_unprefixed(self):
        for path in SUGGESTING:
            for kind, name in BRACKETED.findall(read(path)):
                with self.subTest(path=path, name=f"{kind}[{name}]"):
                    self.assertTrue(name.startswith("SWAB_"))

    def test_names_the_readme_suggests_in_prose_start_with_swab(self):
        text = read("README.md") + read("org-template/README.md")
        names = [m.group(1) or m.group(4) for m in PROSE.finditer(text)]
        self.assertIn("SWAB_SLACK_WEBHOOK_URL", names)  # the pattern still finds them
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(name.startswith("SWAB_"))

    def test_the_installer_offers_to_set_exactly_the_secrets_it_writes(self):
        text = read("installer/gh-git-swabbed")
        # Each channel's block, from its case label to its ;;
        blocks = re.findall(r"\n +([a-z-]+(?: \| [a-z-]+)*)\)\n(.*?)\n +;;", text, re.S)
        labels = [label for label, _ in blocks]
        for expected in ("slack", "jira", "linear", "email", "webhook", "google-sheets",
                         "anthropic | openai | gemini", "claude-code"):
            self.assertIn(expected, labels)
        for label, block in blocks:
            for branch in re.split(r"\n\s*else\n", block):
                written = {n for k, n in REFERENCE.findall(branch) if k == "secrets"}
                offered = set()
                for names in re.findall(r'secrets\+=\(([^)]*)\)', branch):
                    offered |= set(re.findall(r'"([A-Z_]+)"', names))
                with self.subTest(channel=label, branch=branch.strip()[:40]):
                    self.assertEqual(offered, written)

    def test_the_org_example_names_its_token_where_it_explains_it(self):
        text = read("example-org-workflow.yml")
        self.assertIn("It needs one secret, SWAB_ORG_TOKEN:", text)
        self.assertEqual({n for k, n in REFERENCE.findall(text) if k == "secrets"} - {
            "SWAB_AI_API_KEY", "SWAB_SLACK_WEBHOOK_URL", "SWAB_WEBHOOK_URL"}, {"SWAB_ORG_TOKEN"})


if __name__ == "__main__":
    unittest.main()

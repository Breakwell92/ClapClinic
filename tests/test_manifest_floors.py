"""Offline tests for DEV-222: a fix pull request raises the minimum version of
a direct dependency in package.json or composer.json to the version now
locked, and leaves transitive dependencies and anything unclear alone."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import GitSwabbedTestCase
from test_fix_pr import PR_URL, FixPrTestCase, done

NPM_REGEN = ["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit",
             "--no-fund"]
COMPOSER_REGEN = ["composer", "update", "--lock", "--no-install", "--no-scripts",
                  "--no-plugins", "--no-interaction"]

ROOT_PACKAGE = """{
  "name": "root",
  "private": true,
  "workspaces": ["packages/*"],
  "dependencies": {
    "left-pad": "^1.0.0",
    "lodash": "^4.17.0"
  }
}
"""
WITH_OVERRIDES = ROOT_PACKAGE.replace(
    '  }\n}\n', '  },\n  "overrides": {\n    "lodash": "^4.17.0"\n  }\n}\n')
# A workspace package with its own formatting: tabs, no trailing newline.
WORKSPACE_PACKAGE = (
    '{\n\t"name": "a",\n\t"devDependencies": {\n\t\t"minimist": "~1.2.0"\n\t}\n}'
)
NPM_LOCK = {
    "name": "root",
    "lockfileVersion": 3,
    "packages": {
        "": {"name": "root", "workspaces": ["packages/*"],
             "dependencies": {"left-pad": "^1.0.0", "lodash": "^4.17.0"}},
        "node_modules/a": {"resolved": "packages/a", "link": True},
        "node_modules/left-pad": {"version": "1.3.0"},
        "node_modules/lodash": {"version": "4.18.1"},
        "node_modules/minimist": {"version": "1.2.0"},
        "node_modules/qs": {"version": "6.5.3"},
        "packages/a": {"name": "a", "devDependencies": {"minimist": "~1.2.0"}},
        "packages/a/node_modules/minimist": {"version": "1.2.8"},
    },
}
COMPOSER_JSON = """{
    "name": "acme/app",
    "require": {
        "php": ">=8.1",
        "guzzlehttp/psr7": "^1.8",
        "monolog/monolog": "^1.0 || ^2.0"
    },
    "require-dev": {
        "symfony/yaml": "^5.4"
    }
}
"""
COMPOSER_LOCK = {
    "content-hash": "old",
    "packages": [{"name": "guzzlehttp/psr7", "version": "1.9.1"},
                 {"name": "monolog/monolog", "version": "2.9.3"},
                 {"name": "psr/http-message", "version": "1.1"}],
    "packages-dev": [{"name": "symfony/yaml", "version": "v5.4.45"}],
}


def write(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="") as f:
        f.write(text if isinstance(text, str) else json.dumps(text, indent=2) + "\n")


def read(path):
    with open(path, newline="") as f:
        return f.read()


def finding(package, lockfile="package-lock.json", vid=None, events=None, cc=None):
    vid = vid or f"GHSA-{package.replace('/', '-')}"
    if cc is not None and events is not None:
        cc.AFFECTED_RANGES[(vid, package)] = events
    return {"key": f"{vid}|{package}", "id": vid, "package": package, "lockfile": lockfile,
            "fixed_versions": ["9.9.9"], "summary": f"Advisory in {package}",
            "url": f"https://osv.dev/vulnerability/{vid}", "aliases": []}


class RaisedRequirementTest(GitSwabbedTestCase):
    """raised_requirement(): the new requirement, or why there is none."""

    def raise_(self, spec, locked, composer=False, intervals=()):
        return self.cc.raised_requirement(spec, locked, composer, list(intervals))

    def test_the_floor_is_raised_and_the_operator_kept(self):
        for spec, locked, composer, new in (
            ("^4.17.0", "4.17.21", False, "^4.17.21"),
            ("~1.2.0", "1.2.5", False, "~1.2.5"),
            ("^2.1", "2.1.5", True, "^2.1.5"),
            ("^2.1", "v2.1.5", True, "^2.1.5"),  # Composer's v prefix is dropped
            ("^1.0", "1.1", True, "^1.1"),  # and its two-part versions kept
            ("^4", "4.18.1", False, "^4.18.1"),
            ("~1.2", "1.2.8", False, "~1.2.8"),  # npm: <1.3.0 both times
            ("~1.2.0", "1.2.8", True, "~1.2.8"),
            ("^0.2.3", "0.2.5", False, "^0.2.5"),
            ("4.17.20", "4.17.21", False, "4.17.21"),  # exact becomes the fix
            (" ^4.17.0 ", "4.17.21", False, "^4.17.21"),
        ):
            with self.subTest(spec=spec, locked=locked):
                self.assertEqual(self.raise_(spec, locked, composer), (new, None))

    def test_a_floor_already_at_the_locked_version_is_unchanged(self):
        for spec, locked in (("^4.17.21", "4.17.21"), ("4.17.21", "4.17.21"),
                             ("^4.18.0", "4.17.21")):
            with self.subTest(spec):
                self.assertEqual(self.raise_(spec, locked), (None, None))

    def test_anything_but_a_plain_version_range_is_left_alone(self):
        for spec in ("*", "", "latest", "next", "x", "4.x", "4.17", ">=4.17.0",
                     ">=1.0 <2.0", "^4.17.0-beta.1", "git+https://github.com/a/b.git",
                     "github:a/b#v1", "https://example.test/b.tgz", "file:../b",
                     "link:../b", "workspace:*", "workspace:^1.0.0", "npm:other@^1.0.0",
                     "dev-main", "^1.0@dev", "1.0.x-dev as 1.0.1"):
            with self.subTest(spec):
                self.assertEqual(self.raise_(spec, "4.17.21"), (None, None))
                self.assertEqual(self.raise_(spec, "4.17.21", True), (None, None))

    def test_a_single_pipe_or_is_left_and_explained(self):
        self.assertEqual(self.raise_("^1.0 | ^2.0", "2.3.1", True),
                         (None, "it separates its alternatives with a single |"))

    def test_an_exact_version_does_not_jump_a_major_version(self):
        self.assertEqual(self.raise_("4.17.20", "5.0.0"),
                         (None, "the locked version 5.0.0 is a new major version"))
        self.assertEqual(self.raise_("0.2.3", "0.3.0")[1],
                         "the locked version 0.3.0 is a new major version")
        self.assertEqual(self.raise_("0.2.3", "0.2.4"), ("0.2.4", None))

    def test_a_locked_pre_release_or_unusual_version_changes_nothing(self):
        for locked in ("4.18.0-rc.1", "4.17.21.1", "dev-main", "", None):
            with self.subTest(locked):
                self.assertEqual(self.raise_("^4.17.0", locked), (None, None))

    def test_a_raise_that_would_lower_the_maximum_is_left_and_explained(self):
        # Composer reads ~1.2 as <2.0; ~1.4.3 would mean <1.5.
        new, why = self.raise_("~1.2", "1.4.3", composer=True)
        self.assertIsNone(new)
        self.assertEqual(why, "~1.4.3 would also lower its maximum version")
        # ^0 allows anything below 1.0.0; ^0.2.5 only below 0.3.0.
        self.assertEqual(self.raise_("^0", "0.2.5")[1],
                         "^0.2.5 would also lower its maximum version")

    def test_a_locked_version_outside_the_range_is_left_and_explained(self):
        self.assertEqual(self.raise_("^4.17.0", "5.0.1"),
                         (None, "the locked version 5.0.1 is outside it"))

    def test_composer_or_ranges(self):
        all_1x_affected = [((0, 0, 0), (2, 3, 1))]
        only_2x_affected = [((2, 0, 0), (2, 3, 1))]
        partly_1x_affected = [((1, 0, 0), (1, 9, 5)), ((2, 0, 0), (2, 3, 1))]
        # The alternative holding the fix is raised; one that allows only
        # affected versions is dropped; one with none affected is kept.
        self.assertEqual(self.raise_("^1.0 || ^2.0", "2.3.1", True, all_1x_affected),
                         ("^2.3.1", None))
        self.assertEqual(self.raise_("^1.0 || ^2.0", "2.3.1", True, only_2x_affected),
                         ("^1.0 || ^2.3.1", None))
        self.assertEqual(self.raise_("^1.0||^2.0", "2.3.1", True, only_2x_affected),
                         ("^1.0 || ^2.3.1", None))
        # Not clear-cut: say why and change nothing.
        self.assertEqual(self.raise_("^1.0 || ^2.0", "2.3.1", True, partly_1x_affected),
                         (None, "'^1.0' allows both affected and fixed versions"))
        self.assertEqual(
            self.cc.raised_requirement("^1.0 || ^2.0", "2.3.1", True, None),
            (None, "the advisories' version ranges cannot be read to tell which "
                   "alternatives to keep"))
        self.assertEqual(self.raise_("^1.0 || ^1.2", "1.5.0", True, all_1x_affected),
                         (None, "the locked version is in more than one of its alternatives"))
        self.assertEqual(self.raise_("^1.0 || ^2.0", "3.0.0", True, all_1x_affected),
                         (None, "the locked version is in none of its alternatives"))
        # An exact alternative holding the locked version stays as it is.
        self.assertEqual(self.raise_("1.0.0 || 2.3.1", "2.3.1", True, [((1, 0, 0), (1, 0, 1))]),
                         ("2.3.1", None))
        # The same rules for npm.
        self.assertEqual(self.raise_("^1.0.0 || ^2.0.0", "2.3.1", False, only_2x_affected),
                         ("^1.0.0 || ^2.3.1", None))
        # Nothing to change, spacing included.
        self.assertEqual(self.raise_("^1.0 || ^2.3.1", "2.3.1", True, only_2x_affected),
                         (None, None))
        self.assertEqual(self.raise_("^1.0||^2.3.1", "2.3.1", True, only_2x_affected),
                         (None, None))


class AffectedIntervalsTest(GitSwabbedTestCase):
    def test_events_become_merged_intervals(self):
        self.assertEqual(
            self.cc.affected_intervals([
                [{"introduced": "0"}, {"fixed": "1.9.5"}, {"introduced": "2.0.0"},
                 {"fixed": "2.3.1"}],
                [{"introduced": "1.5"}, {"fixed": "2.1.0"}],
                [{"introduced": "3.0.0"}],
            ]),
            [((0, 0, 0), (2, 3, 1)), ((3, 0, 0), None)])

    def test_a_repeated_introduced_keeps_the_earliest(self):
        self.assertEqual(
            self.cc.affected_intervals([[{"introduced": "0"}, {"introduced": "1.0.0"},
                                         {"fixed": "1.2.0"}]]),
            [((0, 0, 0), (1, 2, 0))])

    def test_unmodelled_events_give_none(self):
        for events in ([{"introduced": "0"}, {"last_affected": "1.2.3"}],
                       [{"introduced": "0"}, {"limit": "2.0.0"}],
                       [{"introduced": "0"}, {"fixed": "1.2.3-rc.1"}]):
            with self.subTest(events):
                self.assertIsNone(self.cc.affected_intervals([events]))

    def test_load_findings_keeps_each_advisorys_ranges_for_its_package(self):
        from helpers import fixture
        self.cc.load_findings({}, fixture("fresh.json"))
        self.assertEqual(self.cc.AFFECTED_RANGES[("GHSA-fres-h000-0001", "left-pad")],
                         [[{"introduced": "0"}, {"fixed": "1.3.0"}]])
        self.assertNotIn(("GHSA-fres-h000-0001", "right-pad"), self.cc.AFFECTED_RANGES)

    def test_an_advisory_without_readable_ranges_is_kept_as_unknown(self):
        from helpers import fixture
        with open(fixture("fresh.json")) as f:
            report = json.load(f)
        vuln = report["results"][0]["packages"][0]["vulnerabilities"][0]
        vuln["affected"] = [{"package": {"name": "left-pad", "ecosystem": "npm"},
                             "versions": ["1.0.0"],
                             "ranges": [{"type": "GIT", "events": [{"introduced": "abc"}]}]}]
        write("scan.json", report)
        self.cc.load_findings({}, "scan.json")
        self.assertIsNone(self.cc.AFFECTED_RANGES[("GHSA-fres-h000-0001", "left-pad")])


class SetRequirementTest(GitSwabbedTestCase):
    def test_only_the_version_string_changes(self):
        for text in (WITH_OVERRIDES, WITH_OVERRIDES.replace("\n", "\r\n"),
                     WITH_OVERRIDES.rstrip("\n"), "\ufeff" + WITH_OVERRIDES,
                     WITH_OVERRIDES.replace("  ", "    ")):
            with self.subTest(repr(text[:12])):
                new = self.cc.set_requirement(text, "dependencies", "lodash",
                                              "^4.17.0", "^4.18.1")
                self.assertEqual(new, text.replace('"^4.17.0"', '"^4.18.1"', 1))
                # overrides, which also names lodash, is untouched.
                self.assertEqual(json.loads(new.lstrip("﻿"))["overrides"]["lodash"],
                                 "^4.17.0")

    def test_escaped_strings_are_matched_by_value(self):
        text = '{"require": {"a\\/b": "\\u005e1.0"}}'
        self.assertEqual(self.cc.set_requirement(text, "require", "a/b", "^1.0", "^1.2"),
                         '{"require": {"a\\/b": "^1.2"}}')

    def test_nothing_is_changed_when_it_is_not_where_expected(self):
        for text, section, name, old in (
            (ROOT_PACKAGE, "dependencies", "lodash", "^4.0.0"),  # different value
            (ROOT_PACKAGE, "devDependencies", "lodash", "^4.17.0"),  # no section
            (ROOT_PACKAGE, "dependencies", "underscore", "^1.0.0"),  # no package
            ('{"dependencies": ["lodash"]}', "dependencies", "lodash", "^4.17.0"),
            ("not json", "dependencies", "lodash", "^4.17.0"),
            ('{"dependencies": {"lodash": "^4.17.0"', "dependencies", "lodash", "^4.17.0"),
        ):
            with self.subTest(text=text[:20], section=section, name=name):
                self.assertIsNone(self.cc.set_requirement(text, section, name, old, "^4.18.1"))


class RaiseManifestFloorsTest(GitSwabbedTestCase):
    """raise_manifest_floors() on real files, with the package managers faked."""

    def setUp(self):
        super().setUp()
        from unittest import mock
        self.runs = []
        self.regen_changes = None  # a lockfile path -> text to write when regenerating
        self.regen_fails = False
        patcher = mock.patch.object(self.cc.subprocess, "run", side_effect=self.fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_run(self, cmd, cwd=None, **kwargs):
        self.runs.append((cmd, cwd))
        if cmd not in (NPM_REGEN, COMPOSER_REGEN):
            raise AssertionError(f"unexpected command: {cmd}")
        if self.regen_changes:
            for path, text in self.regen_changes.items():
                write(path, text)
        return done(returncode=1 if self.regen_fails else 0)

    def npm_project(self, folder=""):
        write(os.path.join(folder, "package.json"), ROOT_PACKAGE)
        write(os.path.join(folder, "packages/a/package.json"), WORKSPACE_PACKAGE)
        write(os.path.join(folder, "package-lock.json"), NPM_LOCK)
        return os.path.join(folder, "package-lock.json")

    def test_npm_direct_dependencies_are_raised_in_the_manifest_that_declares_them(self):
        lock = self.npm_project()
        lock_text = read(lock)
        resolved = [finding("lodash"), finding("minimist"), finding("qs")]
        raised, left = self.cc.raise_manifest_floors(resolved, resolved)

        self.assertEqual(left, [])
        self.assertEqual(
            [(c["manifest"], c["section"], c["package"], c["old"], c["new"], c["ids"])
             for c in raised],
            [("package.json", "dependencies", "lodash", "^4.17.0", "^4.18.1",
              ["GHSA-lodash"]),
             # Declared by the workspace package, which has its own copy locked.
             (os.path.join("packages", "a", "package.json"), "devDependencies", "minimist",
              "~1.2.0", "~1.2.8", ["GHSA-minimist"])])
        # Only the version strings changed, formatting included.
        self.assertEqual(read("package.json"),
                         ROOT_PACKAGE.replace('"^4.17.0"', '"^4.18.1"', 1))
        self.assertEqual(read("packages/a/package.json"),
                         WORKSPACE_PACKAGE.replace("~1.2.0", "~1.2.8"))
        # qs is transitive: no manifest names it. The lockfile is brought
        # back in step once, from its own folder.
        self.assertEqual(self.runs, [(NPM_REGEN, ".")])
        self.assertEqual(read(lock), lock_text)

    def test_a_lockfile_in_a_subfolder(self):
        lock = self.npm_project("web")
        raised, _ = self.cc.raise_manifest_floors([finding("lodash", lock)], [])
        self.assertEqual([c["manifest"] for c in raised], [os.path.join("web", "package.json")])
        self.assertEqual(self.runs, [(NPM_REGEN, "web")])

    def test_composer_require_and_require_dev(self):
        write("composer.json", COMPOSER_JSON)
        write("composer.lock", COMPOSER_LOCK)
        resolved = [finding("guzzlehttp/psr7", "composer.lock"),
                    finding("symfony/yaml", "composer.lock"),
                    finding("psr/http-message", "composer.lock"),
                    finding("monolog/monolog", "composer.lock", cc=self.cc,
                            events=[[{"introduced": "0"}, {"fixed": "2.9.3"}]])]
        raised, left = self.cc.raise_manifest_floors(resolved, resolved)

        self.assertEqual([(c["section"], c["package"], c["old"], c["new"]) for c in raised],
                         [("require", "guzzlehttp/psr7", "^1.8", "^1.9.1"),
                          ("require", "monolog/monolog", "^1.0 || ^2.0", "^2.9.3"),
                          ("require-dev", "symfony/yaml", "^5.4", "^5.4.45")])
        self.assertEqual(left, [])
        self.assertEqual(
            read("composer.json"),
            COMPOSER_JSON.replace('"^1.8"', '"^1.9.1"')
            .replace('"^1.0 || ^2.0"', '"^2.9.3"').replace('"^5.4"', '"^5.4.45"'))
        self.assertEqual(self.runs, [(COMPOSER_REGEN, ".")])

    def test_composer_names_match_whatever_their_case(self):
        write("composer.json", COMPOSER_JSON.replace("guzzlehttp/psr7", "GuzzleHttp/Psr7"))
        write("composer.lock", COMPOSER_LOCK)
        raised, _ = self.cc.raise_manifest_floors([finding("guzzlehttp/psr7", "composer.lock")],
                                                  [])
        self.assertEqual([(c["package"], c["new"]) for c in raised],
                         [("GuzzleHttp/Psr7", "^1.9.1")])

    def test_an_unclear_or_range_is_left_and_explained(self):
        write("composer.json", COMPOSER_JSON)
        write("composer.lock", COMPOSER_LOCK)
        f = finding("monolog/monolog", "composer.lock", cc=self.cc,
                    events=[[{"introduced": "1.5.0"}, {"fixed": "1.27.1"},
                             {"introduced": "2.0.0"}, {"fixed": "2.9.3"}]])
        raised, left = self.cc.raise_manifest_floors([f], [f])
        self.assertEqual(raised, [])
        self.assertEqual([(c["package"], c["old"], c["reason"]) for c in left],
                         [("monolog/monolog", "^1.0 || ^2.0",
                           "'^1.0' allows both affected and fixed versions")])
        self.assertEqual(read("composer.json"), COMPOSER_JSON)
        self.assertEqual(self.runs, [])

    def test_an_or_range_with_unknown_affected_versions_is_left_and_explained(self):
        write("composer.json", COMPOSER_JSON)
        write("composer.lock", COMPOSER_LOCK)
        f = finding("monolog/monolog", "composer.lock")
        self.cc.AFFECTED_RANGES[(f["id"], f["package"])] = None
        raised, left = self.cc.raise_manifest_floors([f], [f])
        self.assertEqual(raised, [])
        self.assertIn("cannot be read", left[0]["reason"])

    def test_a_package_npm_overrides_is_left_and_explained(self):
        self.npm_project()
        write("package.json", WITH_OVERRIDES)
        raised, left = self.cc.raise_manifest_floors([finding("lodash"), finding("minimist")], [])
        # minimist, in the workspace, is still raised.
        self.assertEqual([c["package"] for c in raised], ["minimist"])
        self.assertEqual([(c["package"], c["reason"]) for c in left],
                         [("lodash", "npm overrides also sets its version")])
        self.assertEqual(read("package.json"), WITH_OVERRIDES)
        # A key qualified with a version counts too.
        for key in ("lodash@^4.17.0", "lodash@4"):
            with self.subTest(key):
                write("package.json", WITH_OVERRIDES.replace('"lodash": "^4.17.0"\n  }\n}',
                                                             f'"{key}": "4.17.21"\n  }}\n}}'))
                _, left = self.cc.raise_manifest_floors([finding("lodash")], [])
                self.assertEqual([c["reason"] for c in left],
                                 ["npm overrides also sets its version"])

    def test_a_root_package_json_that_is_not_an_object_changes_nothing(self):
        self.npm_project()
        write("package.json", "[]\n")
        self.assertEqual(self.cc.raise_manifest_floors([finding("lodash")], []), ([], []))

    def test_lockfile_entries_outside_the_project_are_ignored(self):
        self.npm_project("web")
        lock = json.loads(json.dumps(NPM_LOCK))
        lock["packages"]["../shared"] = {"name": "shared"}
        lock["packages"]["../shared/node_modules/lodash"] = {"version": "4.18.1"}
        write("web/package-lock.json", lock)
        write("shared/package.json", ROOT_PACKAGE)
        raised, _ = self.cc.raise_manifest_floors([finding("lodash", "web/package-lock.json")],
                                                  [])
        self.assertEqual([c["manifest"] for c in raised], [os.path.join("web", "package.json")])
        self.assertEqual(read("shared/package.json"), ROOT_PACKAGE)

    def test_a_missing_package_manager_puts_everything_back(self):
        self.npm_project()

        def missing(cmd, cwd=None, **kwargs):
            raise FileNotFoundError("npm")

        self.cc.subprocess.run.side_effect = missing
        raised, left = self.cc.raise_manifest_floors([finding("lodash")], [])
        self.assertEqual(raised, [])
        self.assertEqual(left[0]["reason"], "the change could not be made")
        self.assertEqual(read("package.json"), ROOT_PACKAGE)

    def test_manifests_the_ai_changed_are_left_alone(self):
        self.npm_project()
        raised, left = self.cc.raise_manifest_floors([finding("lodash")], [],
                                                     skip={"package.json"})
        self.assertEqual((raised, left), ([], []))
        self.assertEqual(read("package.json"), ROOT_PACKAGE)
        self.assertEqual(self.runs, [])

    def test_a_failed_regeneration_puts_everything_back(self):
        lock = self.npm_project()
        lock_text = read(lock)
        self.regen_fails = True
        self.regen_changes = {lock: "half-written"}
        raised, left = self.cc.raise_manifest_floors([finding("lodash"), finding("minimist")], [])
        self.assertEqual(raised, [])
        self.assertEqual({c["reason"] for c in left},
                         {"the lockfile could not be brought back in step"})
        self.assertEqual(len(left), 2)
        self.assertEqual(read("package.json"), ROOT_PACKAGE)
        self.assertEqual(read("packages/a/package.json"), WORKSPACE_PACKAGE)
        self.assertEqual(read(lock), lock_text)

    def test_a_regeneration_that_moves_a_locked_version_is_undone(self):
        lock = self.npm_project()
        moved = json.loads(json.dumps(NPM_LOCK))
        moved["packages"]["node_modules/qs"]["version"] = "6.14.0"
        self.regen_changes = {lock: json.dumps(moved)}
        raised, left = self.cc.raise_manifest_floors([finding("lodash")], [])
        self.assertEqual(raised, [])
        self.assertEqual(len(left), 1)
        self.assertEqual(read("package.json"), ROOT_PACKAGE)
        self.assertEqual(json.loads(read(lock)), NPM_LOCK)

    def test_other_lockfiles_and_missing_manifests_change_nothing(self):
        write("package-lock.json", NPM_LOCK)  # no package.json beside it
        raised, left = self.cc.raise_manifest_floors(
            [finding("lodash"), finding("requests", "requirements.txt"),
             finding("openssl", "image alpine:3.19")], [])
        self.assertEqual((raised, left, self.runs), ([], [], []))


class FixPrManifestTest(FixPrTestCase):
    """The fix pull request with the manifest step."""

    def setUp(self):
        super().setUp()
        self.regen = []
        self.checkout = {}  # path -> its text at the start, as git would have it
        self.start("package.json", ROOT_PACKAGE)
        self.start("packages/a/package.json", WORKSPACE_PACKAGE)
        self.start("package-lock.json", NPM_LOCK)
        self.cc.AFFECTED_RANGES[(self.lock_finding["id"], "left-pad")] = [
            [{"introduced": "0"}, {"fixed": "1.3.0"}]]

    def start(self, path, text):
        write(path, text)
        self.checkout[path] = read(path)

    def fake_git(self, *args):
        if args[:2] == ("diff", "--name-only"):
            # The lockfile update itself is faked, so it counts as changed.
            self.git_calls.append(args)
            changed = ["package-lock.json"] + [
                p for p, text in self.checkout.items()
                if p != "package-lock.json" and read(p) != text]
            return done("\n".join(changed) + "\n")
        return super().fake_git(*args)

    def fake_run(self, cmd, cwd=None, **kwargs):
        if cmd == NPM_REGEN:
            self.regen.append(cwd)
            return done()
        return super().fake_run(cmd, **kwargs)

    def test_the_pull_request_lists_each_raised_minimum(self):
        self.assertEqual(self.create([self.lock_finding], set()), PR_URL)
        body = self.body()
        self.assertIn(
            "Minimum versions raised to the version now locked:\n- package.json (dependencies): left-pad `^1.0.0` to `^1.3.0`, "
            "for GHSA-fres-h000-0001", body)
        self.assertIn("the minimum versions of the direct dependencies listed below "
                      "were raised", body)
        self.assertEqual(read("package.json"),
                         ROOT_PACKAGE.replace('"left-pad": "^1.0.0"', '"left-pad": "^1.3.0"'))
        self.assertEqual(self.regen, ["."])
        # The manifest is committed with the lockfile.
        add = next(a for a in self.git_calls if a[:1] == ("add",))
        self.assertIn("package.json", add)

    def test_a_transitive_dependency_changes_only_the_lockfile(self):
        transitive = dict(self.lock_finding, package="qs", key="GHSA-fres-h000-0001|qs")
        self.create([transitive], set())
        self.assertNotIn("Minimum versions", self.body())
        self.assertIn("Automated lockfile update", self.body())
        self.assertEqual(read("package.json"), ROOT_PACKAGE)
        self.assertEqual(self.regen, [])

    def test_without_a_re_scan_no_manifest_is_changed(self):
        self.create([self.lock_finding], None)
        self.assertNotIn("Minimum versions", self.body())
        self.assertEqual(read("package.json"), ROOT_PACKAGE)

    def test_no_pull_request_means_no_manifest_change(self):
        # The update did not clear the advisory (the fix needs a new major
        # version, say): no pull request, and the manifest is not touched.
        self.assertIsNone(self.create([self.lock_finding], {self.lock_finding["key"]}))
        self.assertEqual(read("package.json"), ROOT_PACKAGE)
        self.assertEqual(self.regen, [])

    def test_ranges_left_alone_are_listed(self):
        self.start("package.json",
                   ROOT_PACKAGE.replace('"left-pad": "^1.0.0"', '"left-pad": "^0"'))
        lock = json.loads(json.dumps(NPM_LOCK))
        lock["packages"]["node_modules/left-pad"]["version"] = "0.2.5"
        self.start("package-lock.json", lock)
        self.create([self.lock_finding], set())
        self.assertIn(
            "Minimum versions not raised, so these manifests still allow affected versions:\n"
            "- package.json (dependencies): left-pad `^0`: ^0.2.5 would also lower its "
            "maximum version", self.body())

    def test_a_manifest_the_ai_fix_changed_is_not_raised(self):
        ai_version = ROOT_PACKAGE.replace('"^1.0.0"', '"^1.1.0"')
        write("package.json", ai_version)  # differs from the checkout, as an AI edit would
        self.create([self.lock_finding], set())
        self.assertEqual(read("package.json"), ai_version)
        self.assertEqual(self.regen, [])
        self.assertNotIn("Minimum versions raised", self.body())

    def test_a_failed_commit_puts_the_checkout_back(self):
        fake_git = self.fake_git

        def failing_commit(*args):
            if "commit" in args:
                self.git_calls.append(args)
                return done(returncode=1)
            return fake_git(*args)

        self.cc.git.side_effect = failing_commit
        with self.assertRaises(RuntimeError):
            self.create([self.lock_finding], set())
        calls = self.git_calls
        committed = next(i for i, a in enumerate(calls) if "commit" in a)
        # Unstaged first, so the restore below sees the changed files.
        self.assertEqual(calls[committed + 1], ("reset", "-q"))
        self.assertEqual(calls[committed + 2], ("checkout", "-q", "main"))
        self.assertIn(("checkout", "--", "package-lock.json", "package.json"),
                      calls[committed:])

    def test_a_failed_pull_request_puts_the_checkout_back(self):
        def fail_gh(cmd, cwd=None, **kwargs):
            if cmd[:3] == ["gh", "pr", "create"]:
                return done(returncode=1)
            return self.fake_run(cmd, cwd=cwd, **kwargs)

        self.cc.subprocess.run.side_effect = fail_gh
        with self.assertRaises(RuntimeError):
            self.create([self.lock_finding], set())
        calls = self.git_calls
        branched = next(i for i, a in enumerate(calls) if a[:2] == ("checkout", "-b"))
        back = calls.index(("checkout", "-q", "main"))
        self.assertGreater(back, branched)
        # Then the lockfile and the raised manifest are restored from git.
        self.assertIn(("checkout", "--", "package-lock.json", "package.json"), calls[back:])


if __name__ == "__main__":
    unittest.main()

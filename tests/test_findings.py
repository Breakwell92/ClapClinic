"""Offline tests for load_findings() and the seen list."""
import json
import os
import sys
import unittest
from datetime import timedelta

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_findings), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import FIXED_NOW, ClapClinicTestCase, fixture


class LoadFindingsTest(ClapClinicTestCase):
    env = {"LOOKBACK_DAYS": "7"}

    def load(self, name, seen=None, label=None):
        return self.cc.load_findings(seen or {}, fixture(name), label)

    def test_fresh_advisory_is_kept(self):
        findings = self.load("fresh.json")
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f["key"], "GHSA-fres-h000-0001|left-pad")
        self.assertEqual(f["package"], "left-pad")
        self.assertEqual(f["ecosystem"], "npm")
        self.assertEqual(f["installed_version"], "1.0.0")
        # The advisory also lists right-pad 9.9.9; only left-pad's fix counts.
        self.assertEqual(f["fixed_versions"], ["1.3.0"])
        self.assertEqual(f["severity"], "CVSS 7.5")
        self.assertFalse(f["malicious"])
        self.assertEqual(f["published"], "2026-12-09")
        self.assertEqual(f["url"], "https://osv.dev/vulnerability/GHSA-fres-h000-0001")

    def test_old_advisory_is_dropped(self):
        self.assertEqual(self.load("old.json"), [])

    def test_lookback_window_comes_from_the_setting(self):
        # Published 2026-12-09 08:00 and NOW is 2026-12-10 12:00, so the
        # advisory is 28 hours old: outside a 1-day window, inside a 2-day one.
        cc = self.cc
        cc.LOOKBACK_DAYS = 1
        self.assertEqual(self.load("fresh.json"), [])
        cc.LOOKBACK_DAYS = 2
        self.assertEqual(len(self.load("fresh.json")), 1)

    def test_malware_is_kept_whatever_its_age(self):
        findings = self.load("malware.json")
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f["id"], "MAL-2022-0001")
        self.assertTrue(f["malicious"])
        self.assertEqual(f["severity"], "MALICIOUS")
        self.assertEqual(f["published"], "2022-01-15")

    def test_malware_flagged_through_an_alias_is_kept(self):
        findings = self.load("malware_alias.json")
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f["id"], "GHSA-mal0-0000-0001")
        self.assertEqual(f["aliases"], ["MAL-2022-0002"])
        self.assertTrue(f["malicious"])
        self.assertEqual(f["severity"], "MALICIOUS")

    def test_withdrawn_advisory_is_dropped(self):
        self.assertEqual(self.load("withdrawn.json"), [])

    def test_ghsa_and_cve_pair_is_reported_once(self):
        findings = self.load("alias_pair.json")
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f["id"], "GHSA-pair-0000-0001")
        self.assertEqual(f["aliases"], ["CVE-2026-99999"])
        self.assertEqual(f["severity"], "HIGH")  # database_specific wins over CVSS

    def load_report(self, report):
        path = os.path.join(self.tmpdir, "report.json")
        with open(path, "w") as f:
            json.dump(report, f)
        return self.cc.load_findings({}, path)

    def fresh_report(self):
        with open(fixture("fresh.json")) as f:
            return json.load(f)

    def test_package_repeated_for_the_same_lockfile_is_reported_once(self):
        # osv-scanner 2.7's transitive-dependency step adds a second result
        # for the same path (source type "unknown") that lists the direct
        # package again with the same advisories.
        report = self.fresh_report()
        [result] = report["results"]
        repeat = json.loads(json.dumps(result))
        repeat["source"]["type"] = "unknown"
        report["results"].append(repeat)
        findings = self.load_report(report)
        self.assertEqual([f["key"] for f in findings], ["GHSA-fres-h000-0001|left-pad"])

    def test_transitive_repeat_with_a_normalised_version_is_reported_once(self):
        # requirements.txt "Django==3.2" comes back as 3.2 in the lockfile
        # result and as 3.2.0 in the transitive one.
        report = self.fresh_report()
        [result] = report["results"]
        repeat = json.loads(json.dumps(result))
        repeat["source"]["type"] = "unknown"
        repeat["packages"][0]["package"]["version"] = "1.0.0.0"
        # The transitive result can come first; the lockfile's entry wins.
        report["results"].insert(0, repeat)
        findings = self.load_report(report)
        self.assertEqual([f["installed_version"] for f in findings], ["1.0.0"])

    def test_package_only_in_the_transitive_result_is_reported(self):
        report = self.fresh_report()
        [result] = report["results"]
        extra = json.loads(json.dumps(result))
        extra["source"]["type"] = "unknown"
        extra["packages"][0]["package"]["name"] = "pad-core"
        for vuln in extra["packages"][0]["vulnerabilities"]:
            for aff in vuln.get("affected") or []:
                aff.setdefault("package", {})["name"] = "pad-core"
        report["results"].append(extra)
        findings = self.load_report(report)
        self.assertEqual(sorted(f["package"] for f in findings), ["left-pad", "pad-core"])

    def test_repeat_listing_the_advisory_under_its_alias_is_reported_once(self):
        report = self.fresh_report()
        [result] = report["results"]
        repeat = json.loads(json.dumps(result))
        vuln = repeat["packages"][0]["vulnerabilities"][0]
        vuln["aliases"] = [vuln["id"]]
        vuln["id"] = "CVE-2026-12345"
        report["results"].append(repeat)
        self.assertEqual(len(self.load_report(report)), 1)

    def test_same_package_in_another_lockfile_is_still_reported(self):
        report = self.fresh_report()
        [result] = report["results"]
        other = json.loads(json.dumps(result))
        other["source"]["path"] = os.path.join(
            os.path.dirname(result["source"]["path"]) or ".", "web", "package-lock.json")
        report["results"].append(other)
        findings = self.load_report(report)
        self.assertEqual(len(findings), 2)
        self.assertEqual(len({f["lockfile"] for f in findings}), 2)

    def test_another_version_in_the_same_lockfile_is_still_reported(self):
        report = self.fresh_report()
        [result] = report["results"]
        pkg = json.loads(json.dumps(result["packages"][0]))
        pkg["package"]["version"] = "1.1.0"
        result["packages"].append(pkg)
        findings = self.load_report(report)
        self.assertEqual(sorted(f["installed_version"] for f in findings), ["1.0.0", "1.1.0"])

    def test_already_seen_key_is_skipped(self):
        seen = {"GHSA-fres-h000-0001|left-pad": (FIXED_NOW - timedelta(days=1)).isoformat()}
        self.assertEqual(self.load("fresh.json", seen), [])

    def test_seen_key_for_another_package_does_not_skip(self):
        seen = {"GHSA-fres-h000-0001|other-pkg": FIXED_NOW.isoformat()}
        self.assertEqual(len(self.load("fresh.json", seen)), 1)

    def test_image_report_uses_the_label(self):
        findings = self.load("image.json", label="image alpine:3.19")
        self.assertEqual(len(findings), 1)  # the 2021 advisory is too old
        f = findings[0]
        self.assertEqual(f["key"], "ALPINE-CVE-2026-11111|openssl|image alpine:3.19")
        self.assertEqual(f["lockfile"], "image alpine:3.19")
        self.assertEqual(f["ecosystem"], "Alpine:v3.19")
        self.assertEqual(f["fixed_versions"], ["3.1.5-r0"])
        self.assertEqual(f["severity"], "CVSS 9.8")

    def test_image_seen_key_does_not_hide_the_same_issue_in_a_lockfile(self):
        seen = {"ALPINE-CVE-2026-11111|openssl": FIXED_NOW.isoformat()}
        self.assertEqual(len(self.load("image.json", seen, "image alpine:3.19")), 1)

    def test_missing_report_gives_no_findings(self):
        self.assertEqual(self.cc.load_findings({}, "does-not-exist.json"), [])

    def test_unreadable_report_gives_no_findings(self):
        with open("broken.json", "w") as f:
            f.write("{not json")
        self.assertEqual(self.cc.load_findings({}, "broken.json"), [])

    def test_default_path_is_scan_file(self):
        with open(fixture("fresh.json")) as src, open("osv-results.json", "w") as dst:
            dst.write(src.read())
        self.assertEqual(len(self.cc.load_findings({})), 1)


class SeenListTest(ClapClinicTestCase):
    def write_seen(self, data):
        os.makedirs(os.path.dirname(self.cc.SEEN_FILE), exist_ok=True)
        with open(self.cc.SEEN_FILE, "w") as f:
            json.dump(data, f)

    def test_default_location(self):
        self.assertEqual(self.cc.SEEN_FILE, ".clap-clinic/seen.json")

    def test_missing_file_gives_empty_list(self):
        self.assertEqual(self.cc.load_seen(), {})

    def test_unreadable_file_gives_empty_list(self):
        os.makedirs(".clap-clinic")
        with open(self.cc.SEEN_FILE, "w") as f:
            f.write("not json")
        self.assertEqual(self.cc.load_seen(), {})

    def test_entries_older_than_30_days_are_forgotten(self):
        recent = (FIXED_NOW - timedelta(days=29)).isoformat()
        old = (FIXED_NOW - timedelta(days=31)).isoformat()
        self.write_seen({"A|pkg": recent, "B|pkg": old})
        self.assertEqual(self.cc.load_seen(), {"A|pkg": recent})

    def test_save_then_load_round_trips(self):
        seen = {"GHSA-fres-h000-0001|left-pad": FIXED_NOW.isoformat()}
        self.cc.save_seen(seen)
        self.assertTrue(os.path.isfile(".clap-clinic/seen.json"))
        self.assertEqual(self.cc.load_seen(), seen)

    def test_save_creates_nested_directory_from_setting(self):
        cc = self.cc
        cc.SEEN_FILE = os.path.join("state", "nested", "seen.json")
        cc.save_seen({"X|y": FIXED_NOW.isoformat()})
        self.assertTrue(os.path.isfile(cc.SEEN_FILE))


class SeenFileSettingTest(ClapClinicTestCase):
    env = {"SEEN_FILE": "custom/seen.json", "SCAN_FILE": "custom-scan.json", "LOOKBACK_DAYS": "3"}

    def test_settings_come_from_the_environment(self):
        self.assertEqual(self.cc.SEEN_FILE, "custom/seen.json")
        self.assertEqual(self.cc.SCAN_FILE, "custom-scan.json")
        self.assertEqual(self.cc.LOOKBACK_DAYS, 3)


if __name__ == "__main__":
    unittest.main()

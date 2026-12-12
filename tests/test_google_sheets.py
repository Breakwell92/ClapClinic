"""Offline tests that notify_google_sheets() quotes the tab name in the A1
ranges it sends, so names with spaces or apostrophes work."""
import json
import os
import sys
import unittest
import urllib.parse
from unittest import mock

# Lets this file run by its dotted name too (python3 -m unittest
# tests.test_google_sheets), not only through discover -s tests.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import ClapClinicTestCase, load_clap_clinic

BASE = "https://sheets.example.invalid/v4/spreadsheets/sheet-id/values/"


class Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.data).encode()


def finding():
    return {
        "key": "GHSA-1|left-pad", "id": "GHSA-1", "package": "left-pad",
        "installed_version": "1.0.0", "fixed_versions": ["1.0.1"], "severity": "HIGH",
        "url": "https://osv.dev/vulnerability/GHSA-1",
    }


class SheetRangeTest(ClapClinicTestCase):
    def urls(self, tab=None):
        """Returns the read URL (header check) and the append URL."""
        env = {"GOOGLE_SHEETS_ID": "sheet-id",
               "GOOGLE_SHEETS_API": "https://sheets.example.invalid/v4/spreadsheets"}
        if tab is not None:
            env["GOOGLE_SHEETS_TAB"] = tab
        cc = load_clap_clinic(self, env)
        read, posted = [], []

        def urlopen(req, timeout=None):
            read.append(req.full_url)
            return Response({"values": [["Date"]]})

        with mock.patch.object(cc, "google_access_token", return_value="token"), \
                mock.patch.object(cc.urllib.request, "urlopen", urlopen), \
                mock.patch.object(cc, "post_json",
                                  lambda url, data, headers: posted.append(url)):
            cc.notify_google_sheets("title", "body", {"findings": [finding()], "pr_url": ""})
        [read_url], [post_url] = read, posted
        self.assertTrue(read_url.startswith(BASE), read_url)
        self.assertTrue(post_url.startswith(BASE), post_url)
        post_path, _, query = post_url[len(BASE):].partition("?")
        self.assertEqual(query, "valueInputOption=RAW&insertDataOption=INSERT_ROWS")
        self.assertTrue(post_path.endswith(":append"), post_path)
        return read_url[len(BASE):], post_path[:-len(":append")]

    def test_name_with_a_space_is_quoted(self):
        read, append = self.urls("Security log")
        self.assertEqual(read, urllib.parse.quote("'Security log'!A1:A1", safe=""))
        self.assertEqual(read, "%27Security%20log%27%21A1%3AA1")
        self.assertEqual(append, urllib.parse.quote("'Security log'", safe=""))

    def test_default_sheet1_still_works(self):
        read, append = self.urls()
        self.assertEqual(urllib.parse.unquote(read), "'Sheet1'!A1:A1")
        self.assertEqual(urllib.parse.unquote(append), "'Sheet1'")

    def test_apostrophe_is_doubled(self):
        read, append = self.urls("Dan's log")
        self.assertEqual(urllib.parse.unquote(read), "'Dan''s log'!A1:A1")
        self.assertEqual(urllib.parse.unquote(append), "'Dan''s log'")

    def test_characters_that_mean_something_in_a_url_stay_in_the_name(self):
        # A / ? # or & in the tab name must not change the request path or
        # start a query string.
        read, append = self.urls("a/b?c#d&e")
        self.assertEqual(urllib.parse.unquote(read), "'a/b?c#d&e'!A1:A1")
        self.assertNotIn("/", read)
        self.assertNotIn("?", append)


if __name__ == "__main__":
    unittest.main()

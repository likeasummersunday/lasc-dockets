"""Offline tests for check_dockets parsing and diffing (no network).

Run: python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import check_dockets as cd  # noqa: E402

NAV = '<div class="quickNavigation">Case Information | Register Of Actions</div>'

RESULT_PAGE = f"""
<html><body>
<a name="CaseInformation"></a>{NAV}
<table class="dataTable">
  <tr><td class="KeyField">  CASE INFORMATION: </td><td>25STCV00001</td></tr>
  <tr><td class="KeyField"> Case Title: </td><td>A VS B</td></tr>
  <tr><td class="KeyField">Status: </td><td>Pending</td></tr>
</table>
<p>Click here to access document images for this case.</p>
<table class="dataTable">
  <tr><td class="KeyField">Consolidation</td><td>25STCV00002</td><td>8/11/2026</td></tr>
</table>
<form><table width="100%"><tr><td><input type="submit" value="New Search"/></td></tr></table></form>
<a name="FutureHearings"></a>{NAV}
<a name="Parties"></a>{NAV}
<table class="dataTable">
  <tr><td class="KeyField">DOE JOHN</td><td>Defendant</td></tr>
</table>
<a name="DocumentsFiled"></a>{NAV}
<table class="dataTable">
  <tr><td class="KeyField">12/2/2026</td><td>
      Proof of Personal Service
  </td><td>Filed by Plaintiff</td></tr>
</table>
<a name="PastProceedings"></a>{NAV}
<table class="dataTable">
  <tr><td class="KeyField">11/18/2026 08:30 AM</td><td>Department  617</td>
      <td> Case Management Conference </td><td>
Held - Continued
      </td></tr>
</table>
<a name="RegisterOfAction"></a>{NAV}
<table class="dataTable">
  <tr><td class="KeyField">12/3/2026</td><td>Entry two</td></tr>
  <tr><td class="KeyField">12/2/2026</td><td>Entry one</td></tr>
  <tr><td class="KeyField">12/2/2026</td><td>Entry one</td></tr>
</table>
</body></html>
"""


class ParseTests(unittest.TestCase):
    def test_parses_sections(self):
        p = cd.parse_case(RESULT_PAGE, "25STCV00001")
        self.assertEqual(p["info"]["Case Title"], "A VS B")
        self.assertEqual(p["info"]["Status"], "Pending")
        self.assertEqual(p["related"],
                         [["Consolidation", "25STCV00002", "8/11/2026"]])
        # An empty section must not borrow the next section's table.
        self.assertEqual(p["FutureHearings"], [])
        self.assertEqual(p["Parties"], [["DOE JOHN", "Defendant"]])
        self.assertEqual(p["DocumentsFiled"],
                         [["12/2/2026", "Proof of Personal Service",
                           "Filed by Plaintiff"]])
        self.assertEqual(p["PastProceedings"][0],
                         ["11/18/2026 08:30 AM", "Department 617",
                          "Case Management Conference", "Held - Continued"])
        self.assertEqual(len(p["RegisterOfAction"]), 3)

    def test_wrong_case_rejected(self):
        with self.assertRaises(cd.LookupError_):
            cd.parse_case(RESULT_PAGE, "25STCV09999")

    def test_no_match(self):
        page = "<html><body>No match found for case number X.</body></html>"
        with self.assertRaisesRegex(cd.LookupError_, "No match found"):
            cd.parse_case(page, "X")


class DiffTests(unittest.TestCase):
    def setUp(self):
        self.cur = cd.parse_case(RESULT_PAGE, "25STCV00001")

    def test_first_run_has_no_diff(self):
        self.assertIsNone(cd.diff_against(None, self.cur))

    def test_new_and_duplicate_rows(self):
        prev = {"RegisterOfAction": ["12/2/2026 | Entry one"],
                "FutureHearings": ["1/1/2027 | old"]}
        d = cd.diff_against(prev, self.cur)
        # The second identical "Entry one" row is new; counts matter.
        self.assertEqual(d["roa"], ["12/3/2026 | Entry two",
                                    "12/2/2026 | Entry one"])
        self.assertEqual(d["hearings_added"], [])
        self.assertEqual(d["hearings_dropped"], ["1/1/2027 | old"])

    def test_no_change(self):
        prev = cd.snapshot_of(self.cur)
        d = cd.diff_against(prev, self.cur)
        self.assertEqual(d, {"roa": [], "hearings_added": [],
                             "hearings_dropped": []})


if __name__ == "__main__":
    unittest.main()

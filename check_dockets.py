"""
LASC Docket Checker

Looks up each case on the LASC civil Case Summary page and writes
docket_report.md. The court moved the lookup in December 2026 from the old
"Civil Case Access" page (an iframe form) to:

    https://www.lacourt.ca.gov/casesummary/v2web3/?casetype=civil

The new page is a plain HTML form (case number + anti-forgery token), so no
browser is needed: GET the form, POST the case number, parse the result.

The report lists, for each case: new Register of Actions entries and changed
future hearings since the last run (from docket_snapshot.json), then the full
case information, future hearings, register of actions, past proceedings,
documents filed and parties.

Exit status is 1 if any case could not be read, so the workflow run shows as
failed; the report is still written (with a WARNING block for that case) and
that case's previous snapshot is kept.
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

CASES = [
    {"number": "24STCV08032", "name": "Doi Case"},
    {"number": "24STCV05152", "name": "Scenic Case"},
    {"number": "24STCV10654", "name": "Jan's Towing Case"},
    {"number": "25STCV06166", "name": "Tesoro Case"},
    {"number": "26STCV31237", "name": "Giron v. Interinsurance Case"},
]

SEARCH_URL = os.environ.get(
    "LASC_CASE_SUMMARY_URL",
    "https://www.lacourt.ca.gov/casesummary/v2web3/?casetype=civil",
)
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
CENTRAL = ZoneInfo("America/Chicago")
REPORT_PATH = "docket_report.md"
SNAPSHOT_PATH = "docket_snapshot.json"
ATTEMPTS = 3
# When LASC is unreachable for a few minutes (12/17/2026: every case timed
# out), the per-case retries above end within a minute. Cases that still
# fail get more rounds after these waits, in seconds, before the report is
# written with a WARNING.
RETRY_ROUND_WAITS = tuple(
    int(x) for x in os.environ.get("LASC_RETRY_ROUND_WAITS", "300,900").split(",")
    if x.strip())

# Anchor names on the result page, in the order they are reported.
SECTIONS = [
    ("CaseInformation", "Case Information"),
    ("FutureHearings", "Future Hearings"),
    ("RegisterOfAction", "Register of Actions"),
    ("PastProceedings", "Past Proceedings"),
    ("DocumentsFiled", "Documents Filed"),
    ("Parties", "Party Information"),
]


class LookupError_(Exception):
    """The court site answered, but not with a case summary."""


def norm(text):
    return re.sub(r"\s+", " ", text or "").strip()


def page_excerpt(soup, limit=800):
    for tag in soup(["script", "style"]):
        tag.decompose()
    return norm(soup.get_text(" "))[:limit]


# ---------------------------------------------------------------- fetching

def fetch_case_html(session, case_number):
    """GET the search form, POST the case number, return the result HTML."""
    r = session.get(SEARCH_URL, timeout=60)
    r.raise_for_status()
    form_page = BeautifulSoup(r.text, "html.parser")
    token = form_page.find("input", {"name": "__RequestVerificationToken"})
    if form_page.find("input", {"name": "txtCaseNumber"}) is None or token is None:
        raise LookupError_(
            "Search form not found at " + SEARCH_URL +
            " (the page may have moved again). Page text: " +
            page_excerpt(form_page))
    data = {
        "txtCaseNumber": case_number,
        "ddlCourthouse": "",
        "action": "Search",
        "__RequestVerificationToken": token.get("value", ""),
    }
    r = session.post(SEARCH_URL, data=data, timeout=90,
                     headers={"Referer": SEARCH_URL})
    r.raise_for_status()
    return r.text


# ----------------------------------------------------------------- parsing

def split_sections(html):
    """Map anchor name -> HTML between that anchor and the next one."""
    marks = [(m.start(), m.group(1)) for m in
             re.finditer(r'<a\s+name="([A-Za-z]+)"\s*>\s*</a>', html)]
    out = {}
    for i, (pos, name) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(html)
        out[name] = html[pos:end]
    return out


def section_tables(section_html):
    """Each dataTable in the section, as rows of non-empty cell texts."""
    soup = BeautifulSoup(section_html, "html.parser")
    tables = []
    for table in soup.find_all("table", class_="dataTable"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [norm(td.get_text(" ")) for td in tr.find_all("td")]
            cells = [c for c in cells if c]
            if cells:
                rows.append(cells)
        tables.append(rows)
    return tables


def table_rows(section_html):
    """Rows of the section's first dataTable."""
    tables = section_tables(section_html)
    return tables[0] if tables else []


def parse_case(html, case_number):
    """Parse a Case Summary result page into a dict of sections."""
    sections = split_sections(html)
    if "CaseInformation" not in sections:
        soup = BeautifulSoup(html, "html.parser")
        text = page_excerpt(soup)
        if "no match found" in text.lower():
            raise LookupError_(f"LASC says: No match found for {case_number}.")
        raise LookupError_("No case summary in the response. Page text: " + text)

    info_tables = section_tables(sections["CaseInformation"])
    info = {}
    for cells in (info_tables[0] if info_tables else []):
        if len(cells) >= 2:
            info[cells[0].rstrip(":").strip()] = " ".join(cells[1:])
    shown = info.get("CASE INFORMATION", "")
    if shown.upper() != case_number.upper():
        raise LookupError_(
            f"Result page is for case '{shown}', not {case_number}.")

    # A second table, when present, lists related and consolidated cases
    # (e.g. "Consolidation | 24STCV08032 | 8/11/2026").
    parsed = {"info": info,
              "related": [r for t in info_tables[1:] for r in t]}
    for anchor, _title in SECTIONS[1:]:
        parsed[anchor] = table_rows(sections.get(anchor, ""))
    return parsed


# ------------------------------------------------------------- snapshot diff

def row_key(cells):
    return " | ".join(cells)


def diff_against(previous, current):
    """New ROA rows, and hearings added/dropped, versus the last snapshot."""
    if not previous:
        return None
    old_roa = list(previous.get("RegisterOfAction", []))
    new_rows = []
    for key in (row_key(c) for c in current["RegisterOfAction"]):
        if key in old_roa:
            old_roa.remove(key)
        else:
            new_rows.append(key)
    old_fh = set(previous.get("FutureHearings", []))
    cur_fh = [row_key(c) for c in current["FutureHearings"]]
    return {
        "roa": new_rows,
        "hearings_added": [h for h in cur_fh if h not in old_fh],
        "hearings_dropped": [h for h in previous.get("FutureHearings", [])
                             if h not in set(cur_fh)],
    }


def snapshot_of(parsed):
    return {
        "RegisterOfAction": [row_key(c) for c in parsed["RegisterOfAction"]],
        "FutureHearings": [row_key(c) for c in parsed["FutureHearings"]],
    }


def load_snapshot():
    try:
        with open(SNAPSHOT_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


# --------------------------------------------------------------- rendering

def render_case(case, parsed, diff, checked_at):
    num, name = case["number"], case["name"]
    out = [f"## {name} — {num}\n"]
    info = parsed["info"]
    out.append(f"*Read from LASC at {checked_at}.*\n")

    out.append("### Changes since last report\n")
    if diff is None:
        out.append("- (No earlier snapshot for this case; everything below "
                   "is the baseline.)\n")
    elif not (diff["roa"] or diff["hearings_added"] or diff["hearings_dropped"]):
        out.append("- No new Register of Actions entries; future hearings "
                   "unchanged.\n")
    else:
        for h in diff["hearings_added"]:
            out.append(f"- **Hearing added:** {h}")
        for h in diff["hearings_dropped"]:
            out.append(f"- **Hearing no longer listed:** {h}")
        for r in diff["roa"]:
            out.append(f"- **New ROA entry:** {r}")
        out.append("")

    out.append("### Case Information\n")
    for k, v in info.items():
        label = "Case Number" if k == "CASE INFORMATION" else k
        out.append(f"- **{label}:** {v}")
    for cells in parsed["related"]:
        out.append(f"- **{cells[0]}:** " + " \u2014 ".join(cells[1:]))
    out.append("")

    for anchor, title in SECTIONS[1:]:
        rows = parsed[anchor]
        out.append(f"### {title} ({len(rows)})\n")
        if not rows:
            out.append("- None listed.\n")
            continue
        for cells in rows:
            out.append("- " + " — ".join(cells))
        out.append("")
    return "\n".join(out)


def render_failure(case, message):
    return (f"## {case['name']} — {case['number']}\n\n"
            f"> WARNING: Could not read this case from LASC. {message}\n"
            f"> Check it by hand at {SEARCH_URL}\n")


# -------------------------------------------------------------------- main

def check_case(case):
    """Return the parsed case, retrying network and page errors."""
    last = None
    for attempt in range(1, ATTEMPTS + 1):
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})
        try:
            html = fetch_case_html(session, case["number"])
            return parse_case(html, case["number"])
        except LookupError_ as e:
            last = str(e)
            if "No match found" in last:
                break
        except requests.RequestException as e:
            last = f"{type(e).__name__}: {e}"
        if attempt < ATTEMPTS:
            time.sleep(10 * attempt)
    raise LookupError_(last)


def main():
    now = datetime.now(CENTRAL)
    stamp = now.strftime("%A, %B %d, %Y at %I:%M %p %Z")
    report = [
        "# LASC Active Case Docket Report",
        f"\n**Generated:** {stamp}",
        "\n**Ryan Levihn-Coon - Pro Per Plaintiff**\n",
        "> Always verify dates against the official record. Automated read of "
        "the LASC Case Summary page; it is not the official record and may "
        "contain errors.\n",
        f"Source: {SEARCH_URL}\n",
        "---\n",
    ]

    previous = load_snapshot()
    snapshot = dict(previous)
    failures = []

    results = {}
    errors = {}
    pending = list(CASES)
    for round_no, wait in enumerate((0,) + RETRY_ROUND_WAITS):
        if not pending:
            break
        if wait:
            print(f"Waiting {wait} s before retry round {round_no} for "
                  + ", ".join(c["number"] for c in pending) + "...")
            time.sleep(wait)
        still = []
        for case in pending:
            num = case["number"]
            print(f"Checking {case['name']} ({num})...")
            try:
                results[num] = (check_case(case),
                                datetime.now(CENTRAL).strftime("%I:%M %p %Z"))
            except LookupError_ as e:
                print(f"  FAILED: {e}")
                errors[num] = str(e)
                if "No match found" not in str(e):
                    still.append(case)
            else:
                errors.pop(num, None)
                print(f"  ok: {len(results[num][0]['RegisterOfAction'])} ROA "
                      f"entries, {len(results[num][0]['FutureHearings'])} "
                      f"future hearings")
        pending = still

    for case in CASES:
        num = case["number"]
        if num in results:
            parsed, checked = results[num]
            diff = diff_against(previous.get(num), parsed)
            report.append(render_case(case, parsed, diff, checked))
            snapshot[num] = snapshot_of(parsed)
        else:
            failures.append(num)
            report.append(render_failure(case, errors[num]))
        report.append("---\n")

    if failures:
        report.insert(5, "> **WARNING: these cases could not be read: "
                         + ", ".join(failures) + ".**\n")

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    snapshot["_updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"Report written to {REPORT_PATH}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

# lasc-dockets

## Check LASC Dockets (`check_dockets.py`)

Runs weekdays at 12:00 UTC (and on demand from the Actions tab). For each case
in `CASES` it looks the case up on the LASC civil Case Summary page,
<https://www.lacourt.ca.gov/casesummary/v2web3/?casetype=civil>, writes
`docket_report.md`, emails it, and commits it.

- The page is a plain HTML form, so the script uses `requests` and
  BeautifulSoup; no browser. If LASC moves the page again, set the
  `LASC_CASE_SUMMARY_URL` environment variable or change `SEARCH_URL`.
- Each case section starts with **Changes since last report**: new Register of
  Actions entries and future hearings added or dropped, compared with
  `docket_snapshot.json` (written on every run and committed with the report).
- If a case cannot be read, its section shows a WARNING, the email subject says
  so, the run is marked failed, and that case's previous snapshot is kept.
- Offline parser tests: `python -m unittest discover -s tests`.

The report is an automated read of the court's website, not the official
record.

## Verify Citations (`verify_citations.py`)

Run "Verify Citations" from the Actions tab and paste a draft, or commit
`draft_to_check.txt`.

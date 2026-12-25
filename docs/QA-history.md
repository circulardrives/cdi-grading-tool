# Test plan for scan history and inventory

Use an isolated copy of the data directory and a disposable API instance. Do not use production records in deletion tests. Document the package version, OS, browser, test dataset and failing scan IDs. Remove serials, technician names, credentials and customer notes from shared output.

## Automated checks

From the repository root, with developer and API dependencies installed, run

```bash
python -m pytest --no-cov -q tests/test_history.py tests/test_inventory.py tests/test_saved_report.py tests/test_remote_selftest_reports.py
python -m pytest --no-cov -q tests/test_api.py -k history
```

The tests cover imports, version checks, rollback, concurrent recording, authenticated reads, atomic edits, duplicate protection, filtered CSV safety, analytics counts and offline rendering. The release gate is zero unexpected failures. Run the full suite separately under the repository coverage settings.

## Upgrade and recovery · #142

1. On a stopped copy of an earlier installation, count legacy history JSON files, choose two valid snapshots from different benches and record their IDs, timestamps and grade counts. Include an older record without an ungraded count. Keep an untouched backup.
2. Start the new API against the copy. Compare history counts and selected device payloads. Expect the original IDs, matching grades and a default ungraded count of zero for the older record. The SQLite file should be readable only by the service account.
3. Restart twice. Check that totals stay constant. Run one additional mock scan. Confirm it appears once and no new per-scan JSON file is created. Request pages with a machine filter and verify order by UTC time.
4. Stop the API. Check the database, then restart.

```bash
sqlite3 "$CDI_HEALTH_DATA_DIR/scan-history/history.sqlite3" 'PRAGMA user_version; PRAGMA integrity_check; PRAGMA foreign_key_check;'
```

Expect version 1, `ok` and no foreign-key violations. Restore the backup in a separate directory to verify rollback. An older API cannot import the new SQLite scans automatically.

Test retention in a disposable copy by setting `CDI_HEALTH_HISTORY_MAX_SCANS=2`. Record three new mock scans on a single bench. Confirm only its two newest mock scans remain, other benches and live records are untouched, and restarting without a new scan prunes nothing. Unset the variable and confirm the next scan is retained alongside both previous entries.

## Serial lookup and comparisons · #146, #44

- Scan a mock serial twice with different power-on hours, score, wear and defects. Search by a partial serial and open the exact serial. Expect the latest row once and both dated observations. Open both links and compare each device to its original report.
- Use two snapshots spanning a simulated burn-in. Check score, hours and defect deltas manually. A missing metric must stay unavailable. Reverse the order and select the same scan twice. Expect the UI to prevent a misleading comparison. Different grading profiles should display a warning.
- Repeat with a duplicated serial, different models sharing a serial and one missing serial. Ambiguous entries must block assignment and comparisons. Missing serials stay in scan details and throughput totals.

## Technician workflow · #42, #43, #45, #147, #152, #159

- Select two editable drives. Assign review, hold, technician, bin and a note. Filter by review, then hold. Reload and restart. Expect the same two rows, timestamps and operator. Raw historical grades must remain unchanged.
- Assign an asset tag to one drive. Search using its barcode. Attempt the same tag on the other drive and expect 409 without partial changes. Clear a note and ensure omitted fields persist. Check that a named user cannot impersonate a different operator.
- Submit one batch containing a missing serial and another containing a duplicate. Expect the whole batch to fail. Check a separate mock record with the same serial for isolation.
- Export CSV for the filtered list across multiple pages. Confirm one header and one record per matching serial. Include quotes, commas, Unicode and a note beginning with `=1+1`. The spreadsheet should treat the latter as text. Confirm a missing token is rejected when authentication is enabled.

## Fleet analytics · #157

Create two scans on separate UTC dates, with one repeated serial and one ungraded result. Compare chart counts to the individual history snapshots. Every observation contributes once to throughput. Ungraded drives must not count as failures. Verify one primary failure reason per F. Switch between mock and live history to confirm isolation.

## Saved reports · #149

```bash
out=$(mktemp -d)
cdi-health scan --mock-data src/cdi_health/mock_data -o json > "$out/scan.json"
cdi-health report --from "$out/scan.json" --format html --output-file "$out/report.html"
cdi-health report --from "$out/scan.json" --format csv --output-file "$out/report.csv"
```

Compare serials and grades to the input file. Repeat with a downloaded API history object and, on a PDF-enabled machine, `--format pdf`. Confirm that a missing file, ungraded raw SMART input, an output path pointing to the input or a grading override fails without scanning. Restart the API and download a previously generated API report from its report list.

## Cleanup checks · #142, #147

On the disposable copy only, remove the newest scan for a repeated serial. Verify the older scan becomes current and the technician note remains. Delete the last scan for that serial. Confirm the record disappears. Clear the remaining history, restart and verify no deleted legacy scans return.

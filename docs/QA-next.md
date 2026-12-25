# Next release test plan

Follow the [configuration guide](TECHNICIAN_WORKFLOWS.md) in an isolated staging environment. Use disposable data and test keys. Record the commit, OS, hardware, software versions, expected and observed results, and redacted evidence for each case. Track results against [#200](https://github.com/circulardrives/cdi-grading-tool/issues/200). A written procedure is not a pass.

## Coverage by ticket

| Scope | Test procedures |
|---|---|
| Thermal policy, enterprise age, graduated defects and edge cases (#170, #161, #116, #124, #47) | [Grading fixtures and acceptance matrix](QA-grading.md) |
| Bridge and RAID passthrough, SMART, lock and sanitize evidence, firmware and recording type (#150, #151, #154–156) | [Physical validation and read-only checks](QA-grading.md) and the self-test cases below |
| SQLite, migrations, retention, serial history and comparisons (#142, #146, #44) | [Upgrade, isolation, recovery and timeline](QA-history.md) and [dashboard acceptance](QA-dashboard.md) |
| Bulk workflows, notes, inventory, asset tags, QR and ZPL, analytics (#42, #43, #45, #147, #152, #157) | [API and exports](QA-history.md) and [technician interaction and printing](QA-dashboard.md) |
| Recorded reports, signatures and evidence packs (#149, #148, #48) | [Offline rendering](QA-history.md), [print and download](QA-dashboard.md) and the signature cases below |
| Automation, events, integrations, users and audit (#49, #153, #158–160) | Service tests and staged procedures below |
| Engine and dashboard tests, Bun, dependencies and issue reconciliation (#145, #195–199) | Build, negative checks and issue review below |

## Automated baseline

Run the full Python suite with the CI matrix (3.10, 3.12, 3.13). Compare the ATA SSD wear policy expected failures to the existing baseline. Investigate unexpected passes as well as new failures. Run lint, license checks, package installation and mock scan on a clean checkout.

```sh
python -m pip install -e '.[dev,api]'
python -m pip check
python -m pytest tests/test_technician.py -q --no-cov
python -m pytest tests/
pre-commit run --all-files
cd dashboard
bun --version
bun install --frozen-lockfile
bun run lint
bun run typecheck
bun test ./apps/web/tests
bun run build
```

## Service acceptance

| Ticket | Procedure | Expected |
|---|---|---|
| #151 | On an authorized ATA disk and a SAS disk, verify serial and whole-disk path. Check status before starting. Run a short test with wait, then start an extended test and abort it. Compare smartctl logs, CLI, API and dashboard. Replay an old success, an unreadable log and a failed result via fixtures. | Short result comes from a new matching log entry. Aborts and unknown results never count as passes. Repeated starts while busy fail. Partitions are refused. No SMART test starts from an omitted device, a mock server or a Demo action. |
| #153 | On a Linux test host, enable hot-plug. Add and remove test media in bursts. Hold a scan in progress during an event, reconnect the browser, then restart in mock mode. | One debounced refresh per burst. Busy scans retry, removals invalidate stale targets, and no mock server probes live hardware. Check event delivery through the proxy. |
| #160 | Run a clean, a failed, an ungraded and a mixed fixture through JSON and CSV using each policy and the default. Include a device filter and a missing input file. | Outputs parse regardless of policy. Default successful scans exit 0, F exits 2 when selected, ungraded exits 3 when selected, and any prefers 2 for mixed batches. A missing input fails independently. |
| #158 | Configure three named roles and two remote test benches. Try each role on reads, scans, edits, machine management, audit, signing and deletes. Repeat with a bogus key, old shared token, duplicate credentials and insecure file permissions. | Role matrix matches the guide. Invalid tokens get 401, denied named actions get 403. Bad files prevent startup. Audit survives restart and records names and HTTP outcomes without tokens. A failing bench never relabels local results. |
| #148, #48 | With a test key sign a current batch. Verify CLI output and QR digest against the downloaded bytes. Edit one grade, use another public key, try a mock and legacy scan, remove the key and repeat. | Original verifies. Modified or wrong-key documents fail. Nonqualifying scans return 409 and missing configuration returns 503 for a supervisor. Printed and downloaded records agree. No private key is transmitted. |
| #159, #49 | Configure a controlled TLS receiver. Capture a live scan with two devices and a batch disposition. Recompute the MAC independently on exact bytes. Return a redirect and a transient error. Compare inventory JSON and CSV and repeat with mock fixtures. | One scan event and two grading events plus an edit event. MAC matches and changes on tampering. Retries keep the same ID. No redirect forwarding or demo export. Receiver failures do not stop grading. CSV is safe to open in a spreadsheet. |

## Build and release review

- **#145, #198** — Compare CLI, report and dashboard results for the same mixed batch. Install a wheel in a fresh environment. Render saved JSON without network access and verify the packaged CSS and JavaScript load. Confirm both grading profiles and stale-grade warnings survive.
- **#195, #196** — Confirm Bun 1.5.0 locally, in Actions and the Docker builder. Inspect the resolved UI Zod dependency for version 4.6.6 or later. Check that the frozen install leaves the lockfile unchanged. Verify the default-branch alert after promotion to main.
- **#197** — Confirm required CI succeeds only when every dependency succeeds. Exercise the check locally with simulated failure, cancellation and skip results. Inspect Actions annotations. On the PR verify Debian installation on all three images, API health, dashboard container build, and absence of publication jobs. No release tag is needed.
- **#199** — Compare #47 with the binary and abcdf tests, #116 with graduated SCSI tests, #146 with serial search and timeline, #149 with saved-report CLI and API checks, and #48 with signature and report tests. Record remaining gaps before closing tickets. Keep the two ATA wear cases separate until their policy is settled.

## Overview, Drives and standalone reports

1. Load a saved scan with A and B drives, including a drive with defect grade A and age cap B. Check the final grade and serial on Overview, Drives and the HTML report. Confirm the review filter includes the capped drive and the default table includes both grades.
2. Select a bench, search by model and change drive type. Confirm the clickable grade totals match the results for that scope. Toggle a grade twice to restore the full selection.
3. Generate an NVMe-only report, then one with multiple drive types and repeated serials on different benches. Open each file offline. Verify grade filters, search, empty results, reset, dark mode, per-drive evidence, advanced fields and available JSON logs.
4. With a filter applied, check print preview for every drive and its evidence. Confirm the PDF uses the same summary and stays within the page. Open the HTML with scripts disabled and confirm the grade table and evidence remain readable.

## Exit criteria

Require green CI, readable package artifacts and a successful migration and restore on a staging copy. Record physical test results, PDF rendering, barcode and printer output, and receiver integration separately. Stop rollout on silent device loss, false passes, signing of demo inputs, lost edits, unauthorized operations or exposure of credentials. Keep unverified hardware combinations explicit in release notes.

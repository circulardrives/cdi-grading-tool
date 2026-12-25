# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.15.0] - Release candidate

Technicians can track a drive from intake through retests and disposition, compare saved grades, and share the evidence in a standalone report.

### Upgrade notes

- Back up the API data directory before upgrading. Scan history moves to SQLite on first startup. Existing JSON snapshots remain on disk. [Migration and rollback checks](docs/QA-history.md).
- Lifetime NVMe thermal exposure caps grades by duration by default. Active critical thermal faults still fail. Enterprise SATA recognition can change the age cap. Review affected batches before disposition.
- Use Bun 1.5.0 and reinstall from the frozen dashboard lockfile. Zod is updated to the patched 4.6 line.

### Added

- Searchable inventory, per-drive timelines, retest comparisons, batch workflow and disposition edits, labels, exports and fleet trends.
- Explicit ATA/SAS self-tests, bridge and controller discovery, security and sanitize evidence, recording type and firmware warnings.
- Saved JSON reports and scan exit policies. Optional named operators, audit history, signed batch certificates, hot-plug refresh and signed webhooks. [Configuration and limits](docs/TECHNICIAN_WORKFLOWS.md).
- Standalone HTML reports with embedded dashboard fonts, light and dark themes, drive search, grade filters and per-drive evidence. Printing includes every drive even when the screen is filtered.

### Changed

- Overview opens on all drives and keeps **Worth a look** as a filter. The Drives page shows clickable grade counts. Both views use the recorded final grade and show when power-on hours limited the grade.

### Fixed

- On Linux, discovery skips a confirmed MegaRAID logical volume when smartctl also exposes physical targets on the same controller. Physical drives keep their individual transport selectors in reports.
- Scans with `--ignore-nvme` can run without nvme-cli. They still use smartctl to discover controller members presented through SCSI.

## [0.14.1] - 2026-12-24

This patch fixes inconsistent grading records, makes self-test results verifiable and improves privacy for shared mock exports.

### Upgrade notes
- **Check older binary scans before disposition.** A saved scan can have conflicting legacy CDI and final grading fields. Reports and drive details now flag this. Rescan affected drives before reusing them. Historical files remain unchanged.
- **Mock mode disables self-tests.** The CLI rejects mock flags and protocol filters on `selftest` (exit 2). An API started with `--mock-data` or `CDI_HEALTH_API_MOCK_DATA` returns HTTP 403 for local and forwarded self-test operations. Dashboard Demo mode also disables live controls. Already running tests continue.
- **Check scripts that consume exit codes.** Batch `selftest --wait` now exits 1 on a failed, aborted or unconfirmed test, or when a test cannot be started. Inspect each device in the final summary.
- **`cdi-health selftest` starts tests on drives that already have self-test history.** Before, any drive with any old log entry stopped new tests on every drive. Only a test that is still running is left alone now. To look at results without starting a test, use `selftest --device <path> --status`.
- **`selftest --wait` exits 1** when it gives up on a drive after 5 consecutive failed status checks.

### Security
- **`export mock`** also redacts serials found only in an NVMe list, nested fields or labeled smartctl text. Progress output omits the original serial. Check exports created by older versions before sharing.
- **`export mock` and other drives' serials (#188):** exporting `/dev/nvme1` kept the `nvme list` entries for `/dev/nvme10`, `/dev/nvme11`, … with their serial numbers in clear text.
- **`export mock` and unreadable drives (#189):** when the scan recorded the serial as "Not Reported", the real serial read at export time stayed in the smartctl output text and `nvme_cli.id_ctrl.sn`.

### Fixed
- API grading uses one request policy for final grades, certification, eligibility and endurance warnings. Custom score bands respect the missing-data cap. Summary counts follow the recorded grade and applied deductions respect grade floors.
- API wait jobs require a new log entry of the expected type. Status read errors no longer count as completion. The CLI shows history even when the quick status probe succeeds and reports the type of the new test.
- Empty scans produce valid machine-readable output. Verbose scan diagnostics go to stderr.
- The drive panel selects the newest matching saved scan in the history window. A drive with an ambiguous serial requires a matching slot.
- **`selftest --wait` (#182)** treated a failed status check as "complete": it printed "All self-tests completed!" and exited 0 while a test was still running.
- **`selftest --wait -o json|csv` (#183)** printed the summary twice, so stdout was not valid JSON.
- **`selftest` (#184)** never started new tests once any drive had a self-test log entry.
- **Endurance under `abcdf` with `endurance_exceeded_grade: F` (#185):** a drive at exactly the maximum percentage used graded A/90 instead of F. The fail-gate is now ≥ maximum, like grades C and D.
- **Ungraded drives (#186)** are no longer counted as Failed in the scan banner or "At risk" in the HTML summary. They get their own Ungraded count.
- **`points_deducted` (#187)** counted banded and critical deductions, so the dashboard showed more points off than were subtracted (60 points on a 70/C drive).
- **NVMe self-test device fallback (#190):** when `nvme list -o json` failed, namespaces and partitions were tested instead of controllers.
- **`start-local-mock.sh --real-data` (#191)** still served sample data.
- **Hardening (#192):** `--device /dev/nvme0n1p1` matches a scanned `/dev/nvme0n1`; vendor detection ignores case ("Samsung SSD 870 EVO" was UNKNOWN); `docker-up.sh` checks `--bench` before stopping the stack; a failed OpenSeaChest `.deb` install is no longer logged as installed; log colors no longer leak into other handlers; NVMe temperature thresholds of 0 are treated as not reported; a missing `transport_protocol` no longer crashes scoring.

## [0.14.0] - 2026-11-18

A full review of the grading engine, reports, API, dashboard and packaging, plus a check of the spec against NVMe Base 2.4 and OCP 2.7. Several fixes change what a report shows or how a drive grades; read the upgrade notes before rolling this out.

### Upgrade notes
- **Grades can change.** NVMe drives that report only one temperature threshold are no longer failed against the 60 °C HDD fallback. Under `abcdf`, self-test failures on drives past 65,535 power-on hours are now aged correctly, which can lower a grade. Under `binary`, an aborted NVMe self-test no longer fails a drive, and a really failed one now does.
- **Reports look different.** HTML and CSV reports list each drive's deductions again. PDF reports now show the grade table and evidence cards instead of the wide data table.
- **The API refuses to start on a LAN address with the example token** (`replace-with-strong-token`). Set a real token first.
- **Editing a bench's address removes its saved token.** Enter the new bench's token in the same edit.
- **Threshold configs are checked more strictly.** A partial band table that no longer runs in order once merged with the defaults is an error (CLI exit 2, HTTP 400), as is an invalid `nvme.endurance_exceeded_grade`.
- **CSV cells that start with `=`, `+`, `-` or `@` get a leading apostrophe.** Scripts that read model or serial columns should expect it on such values.
- **The Docker API image is about 120 MB larger** (PDF support).

### Security
- **Bench tokens stay with their address:** editing a bench's address no longer sends its saved token to the new address (during the edit, or on later checks and scans). The token is dropped unless a new one is supplied, and the old bench's reported name and cached scan are forgotten. The dashboard's edit dialog asks for the new token.
- **Discovery probes** refuse redirects, ignore proxy environment variables and read at most 64 KiB. A host in a scanned subnet could previously redirect the probe (and the probe token) to any URL and have its JSON returned.
- **Example token refused on the LAN:** the API will not bind a non-loopback address with `CDI_HEALTH_API_TOKEN=replace-with-strong-token` (the value in the example env files) or a blank token.
- **CSV exports** prefix cells that start with `=`, `+`, `-`, `@`, tab or CR with an apostrophe, so drive or bench strings are never run as spreadsheet formulas.
- **API reports:** `output_file` must end in the requested `format`'s extension (a CSV saved as `.html` was served as HTML), and reports requested in the same second can no longer share a file.
- **Token files:** the API token file is installed mode 600 (#163); `docker-up.sh` keeps `deploy/docker/.env` at 600; the dashboard's systemd env file is installed 600.
- **Docs:** CDI Health is not published on PyPI. The README no longer says `pip install cdi-health`, a name this project does not own.

### Fixed
- **Reports show deductions again:** every HTML evidence card said "No score deductions — metrics within policy" and the CSV Deductions column was "—", including for grade F drives (regression in 0.12.0).
- **PDF reports contain the grades:** PDFs rendered only the wide data table, cut off after four columns. They now show the score/grade/status table and each drive's evidence card. Empty categories no longer take a page each.
- **UNGRADED drives never show a grade:** `scan --explain` printed "Grade A, Score 100, Certified: Yes" for a drive whose SMART data could not be read; JSON/YAML/API records kept `certification: "true"` and a `grading_explanation` with a grade.
- **NVMe temperature:** a drive reporting only WCTEMP (or only CCTEMP) had the missing limit filled in from the 55/60 °C HDD fallback and could be graded F below its own warning threshold. NVMe never uses that fallback now, and its thresholds are inclusive (≥ WCTEMP warns, ≥ CCTEMP fails), as `docs/NVME_HEALTH_POLICY.md` states.
- **Self-test recency past 65,535 power-on hours:** ATA/SCSI self-test logs store the hour in 16 bits, so on older drives every failure looked old and was under-penalised (`abcdf`).
- **NVMe failed self-test count** used result 1 (aborted) instead of 5–7 (failed); under `binary` an aborted test graded the drive F.
- **NVMe readiness (#162):** NVMe drives are no longer sent a SCSI TEST UNIT READY through sg3_utils' translation layer, which some firmware rejects and logs as errors. Readiness is the controller state in `/sys/class/nvme/<controller>/state`.
- **SAS identity:** vendor, model and firmware were "Not Reported" for SAS drives scanned with smartctl 7.2 (Ubuntu 22.04).
- **Threshold overrides:** a partial band table (e.g. `reallocated_sectors_bands: {D: 20}`) is rejected when it no longer runs in order once merged with the defaults, instead of silently grading with a mixed table. `nvme.endurance_exceeded_grade` is validated at load.
- **CLI:** `scan --device /dev/nvme12` no longer returns `/dev/nvme1`; `selftest --abort` / `--status` without `--device` exit 2 instead of starting a self-test on every drive.
- **#167 follow-ups:** `capacity` is filled in `scan -o csv` and the drive CSV export; the Docker API image can make PDF reports (new `pdf` extra; image is ~120 MB larger); reports and the CSV `bench` column name a bench added by address by its hostname.
- **Dashboard:** "Scan all benches" also scans the drives on the bench the dashboard runs on.
- **Docker:** demo mode ("Use mock data") works in the Docker stack (the sample-drive path is allowed in the API image).
- **`.deb` / `.rpm` dependency locks:** the package shipped one dependency lock made on Python 3.12. It pinned a release that Python 3.10 cannot install, so the post-install step failed on Ubuntu 22.04. The package now ships a lock per Python version (3.10–3.14) and uses the one for the system `python3`; a newer Python falls back to the package's own requirements.
- **`.deb` install test** runs on Ubuntu 24.04, Debian 12 and Debian 13 (was Ubuntu 22.04 and Debian 12).
- **Host dependency installer:** `install-host-dependencies.sh` no longer aborts with "unbound variable" after installing OpenSeaChest or building nvme-cli.
- **Dashboard systemd env example** uses the variable names the proxy reads (`VITE_CDI_API_PROXY_TARGET`, `CDI_HEALTH_API_TOKEN`).
- **NVMe self-test code 3h** (Host-Initiated Refresh) is recognised instead of shown as "Unknown (3)" / not running.
- **Spec:** `docs/CDI_HEALTH_SPEC.md` and `docs/NVME_HEALTH_POLICY.md` checked against NVMe Base 2.4 and OCP 2.7. Corrected: OCP config key names that did not exist, section/figure references, the meaning of Critical Warning bit 1, and the NVMe fail-gates the core spec did not list (CCTT, EGCWS, OCP C0h). No grading rule changed.

### Added
- **Static public demo** of the dashboard with sample drives (#169).

### Changed
- Bun 1.4.4 for the dashboard (CI, `packageManager`, Docker builder).

## [0.13.1] - 2026-09-26

### Fixed
- **Synology DSM disks:** DSM 7 exposes SATA disks only as `/dev/sata1…N`, which `smartctl --scan-open` doesn't list, so scans found no drives. Whole `/dev/sataN` disks are now added and read with `smartctl -d sat` (spec and non-root sudoers profile updated).
- **Dashboard finding itself:** each API has a persistent `instance_id` in `/health`. Discovery labels the dashboard's own API "This bench", and adding, checking or scanning it as a remote bench is refused.
- **Discovery inside Docker:** with no network entered, the API explains that it can't see the LAN from a container and asks for one (e.g. `192.168.0.0/24`) instead of searching Docker's internal network. `/health` reports `running_in_container`.
- **Dashboard version** in Settings › About is stamped from the release tag (was 0.9.5).
- **Docker bench name:** the API container's hostname is `${CDI_BENCH_HOSTNAME:-cdi-health}` instead of its container ID. A Synology NAS (Container Manager) section was added to the deployment docs.

### Changed
- Release workflow: tags containing `-` (e.g. `v0.13.2-rc1`) publish GitHub pre-releases and don't move the `latest` image tag.

## [0.13.0] - 2026-09-26

### Changed
- **Dashboard redesign** for bench technicians. Five pages: Overview · Drives · Benches · Self-tests · Reports, plus Settings.
  - "Scan all benches" is on every page.
  - Grades are always shown as letter + outcome ("B · Reuse"), and each non-A grade explains itself.
  - Drives is one searchable list (barcode-friendly) with a detail panel and a full-screen drive page (Health log 02h, SMART attributes, OCP C0h with requirement IDs and thresholds, self-test/error logs, raw JSON).
  - Powered-on time is shown as hours plus years/days.
  - Plain-language copy throughout. Demo mode has moved to Settings, with a banner.
  - Light/dark switch and a collapsible sidebar; works on phones and tablets.

### Added
- `GET /api/v1/fleet/devices.csv` and a Drives-page **Download CSV** button. The columns are exactly those of `cdi-health scan -o csv`, taken from saved scans; the all-benches export adds a trailing `bench` column.
- `/health` reports the bench `hostname`; `/machines/{id}/check` stores it as `remote_hostname`.

## [0.12.0] - 2026-09-26

### Added
- **Selectable grading profiles** (`binary` / `abcdf`): Revert Standard graduated A–F pipeline (age cap, defect bands, recency-weighted self-test, tri-state certification) vs CDI v0.11.0-compatible binary fail-gates. Default `abcdf`; use `--grading-profile binary` for prior behavior. (#115–#121, #125)
- **Revert §13/§15 output fields:** `grading_status` / UNGRADED rows for scan failures, `warning_flags`, `fail_reason_codes`, `attribute_grades`, `age_cap_grade`, and related report schema. (#117, #120, #122)
- **Available spare grading (#133):** SSD available spare is the primary SSD health signal and is graded A ≥ 80%, B ≥ 60%, C ≥ 40%, D ≥ AVSPT, F < AVSPT (`nvme.available_spare_bands`); SATA SSD attribute 232 uses the same bands.
- **Warning flags:** `TUR_UNAVAILABLE`, `TUR_NOT_READY` (#128), `POH_NOT_REPORTED` (#129), `MISSING_DEFECT_DATA` (#134), `ENDURANCE_EXCEEDED` (#133).
- **API:** `grading_profile` on scan/report requests; `ungraded` count in summaries; HTTP 409 while drive hardware is busy (#131, #136).
- **CI/release:** pytest on Python 3.10/3.12/3.13, `.deb` install smoke test (Ubuntu 22.04, Debian 12), API container smoke test, `SHA256SUMS`, build-provenance attestations and image SBOMs; releases gated on tests (#140).

### Changed
- **Deduction display (#119):** graduated attribute findings show `[grade X]` / `(grade X)` in CLI explain, HTML evidence, and CSV short form instead of cosmetic `[-N]` point values that are not subtracted under `abcdf`. Non-band warnings still show real arithmetic points.
- **Docker:** single `deploy/docker/docker-compose.yml` + `./scripts/docker-up.sh` entry point (prior host/lan-discover/remote-bench overlays removed).
- **SSD wear policy (#133):** percentage used below 100% never changes the letter grade (−5 at 80%, −10 at 90%). At/past rated endurance a drive grades **C** (**D** with any other warning) instead of F under `abcdf`; `nvme.endurance_exceeded_grade: F` restores the fail-gate. `binary` is unchanged.
- **Missing data (#134):** unreported critical defect counters (ATA 5, HDD 197, SCSI grown defects / uncorrected errors, NVMe spare) cap the grade at B instead of reading as 0 / healthy.
- **Thresholds config (#137):** an explicit `--config` / API `config` that is missing, unparseable, or fails schema validation is a hard error (CLI exit 2, HTTP 400).
- **Security (#132, #138):** discovery never sends the bench token unless `probe_token` is given; constant-time token compare; API data paths restricted to an allowlist; narrowed non-root sudoers profile (sudo ≥ 1.9.10); systemd sandboxing; dashboard no longer embeds the API token in the bundle.
- **Packaging (#141):** postinst fails loudly, restarts the API on upgrade; prerm/postrm added; RPM no longer depends on `python3-venv`; example drop-ins ship under `/usr/share/cdi-health/examples/`.
- **Spec:** `docs/CDI_HEALTH_SPEC.md` documents the abcdf pipeline, SSD endurance/spare policy, readiness, missing-data, self-test decoding, warning flags, and tri-state certification.

### Fixed
- **Operational state / TUR (#123):** `_check_operational_state` treats TUR `"Not Ready"` as Stage 1 F-NO-RESPONSE (in addition to legacy `"Fail"`). After v0.10.0, `state` is the real TUR result and is never overwritten to `"Fail"` by protocol grading.
- **TUR false fails (#128):** sg_turs tool errors / missing sg3_utils no longer fail drives (readiness Unknown); genuine Not Ready is retried after START UNIT; ATA/NVMe Not Ready is waived when SMART data is readable. SCSI Not Ready remains F-NO-RESPONSE.
- **Power-on hours (#129):** unknown POH is "Not Reported", never `0`.
- **NVMe self-test (#130):** Log Page 06h decoded per spec (28-byte entries, result/code nibbles); results 5–7 are failures and 1–4/8/9 aborts, in CLI, API, and scoring. `selftest --wait` no longer reports an empty log as a pass.
- **API UNGRADED (#131):** API scans apply the same UNGRADED/Revert fields as the CLI instead of grading those drives F.
- **ATA SSD wear semantics (#135):** Micron/Crucial 202 and Kingston/SandForce 231 are read as life remaining; HGST/Toshiba/WDC vendor detection fixed.
- **API thresholds (#136):** per-request `config` no longer mutates global thresholds.
- **Dashboard (#143, #144):** Revert fields typed and UNGRADED rendered; history pagination and host filter; stable row keys; a11y fixes; reactive selected host.
- **Versions (#139):** API reports the package version; stale 0.9.5 pins removed from docs and build defaults.

## [0.11.0] - 2026-07-20

### Changed
- Report/API surface and dashboard integration updates (see release notes).
- **Operational-state field meaning (continued from 0.10.0):** top-level `state` remains TUR Ready / Not Ready only. The historic `"Device operational state failed"` deduction still existed in scoring but could not fire on live `"Not Ready"` until later wiring (#123). Defect/SMART/temperature fail-gates remain independent critical deductions — removing scan-time `state="Fail"` overwrites eliminated double-counting, not protection.

### Notes
- Technician packaging docs may still cite **0.9.5** for `.deb` / GHCR; treat this tag as the mid-cycle CLI/API line between 0.9.5 and the grading-profile work on `develop`.

## [0.10.0] - 2026-07-18

### Changed
- **Scan engine hardening:** protocol handlers collect metrics only; deleted scan-time assignments that overwrote TUR `state` with `"Fail"` when defects/SMART failed. `state` is now `"Ready"` / `"Not Ready"` from `sg_turs` (or equivalent).
- **Self-test scoring:** ATA/SCSI self-test failures scored like NVMe (critical deduction / Grade F among recent log entries). Recency-weighted §10 bands arrive later in the `abcdf` profile (#121).
- Subprocess timeouts and stricter smartctl open/parse failure handling; failed opens moved to `devices.failures` (reporting of those rows as UNGRADED landed later — #117 / #122).

### Fixed
- Unified grading on `HealthScoreCalculator` (no divergent legacy grade paths).

## [0.9.5] - 2026-06-21

Current technician release: Docker GHCR images, `.deb` packages, and documentation target **0.9.5**.

### Added
- **Docker host-network overlay** (`deploy/docker/docker-compose.host.yml`): API on the host network for Linux LAN discovery; Mac/Linux dashboard on port 3000 via socat sidecar + nginx in the API network namespace.
- **LAN discovery Docker stack** (`docker-compose.lan-discover.yml`, `./scripts/docker-lan-discover.sh`): dashboard + local bridged API without `BENCH_IP`; enter lab subnet on **Discover** (works on macOS Docker Desktop).
- **`./scripts/docker-reset.sh`**: tear down all compose overlays; `--clear-data` removes cached API scans when switching stacks.
- **Team testing guide** (`docs/TEAM_TESTING.md`): end-to-end validation for bench `.deb` + laptop Docker.

### Changed
- **Dashboard mock data:** fixture scans are opt-in via **Use mock data** on **Discover** (localStorage). Live scans are the default.
- **Docker API:** no longer forces mock via image entrypoint or compose env.
- **Remote-bench script:** `BENCH_IP=… ./scripts/docker-remote-bench.sh` pins all API traffic (including scans) to one bench; primary discovery path is `./scripts/docker-lan-discover.sh`.

### Fixed
- **`.deb` on Python 3.14+:** postinst creates `/opt/cdi-health/venv` and pip-installs the bundled wheel with `[api]` extras (Ubuntu 26+ pydantic-core ABI).
- **Docker host overlay on Mac:** localhost dashboard and API proxy via socat; prefer lan-discover for lab subnet probing on Docker Desktop.
- **Compose overlay switching:** reduced race errors (`No such container`) when moving between host, bridged, and remote-bench stacks.

## [0.9.0] - 2026-05-24

Initial public dashboard/API release line. Use **v0.9.5** for technician deployment.

See git history and [v0.9.0 release notes](https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.9.0) for full 0.9.0 detail.

## Initial beta - 2025-02-01

### Added
- Initial beta release (pre-dashboard CLI line).

[Unreleased]: https://github.com/circulardrives/cdi-grading-tool/compare/v0.15.0...HEAD
[0.15.0]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.15.0
[0.14.1]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.14.1
[0.14.0]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.14.0
[0.13.1]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.13.1
[0.13.0]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.13.0
[0.12.0]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.12.0
[0.11.0]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.11.0
[0.10.0]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.10.0
[0.9.5]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.9.5
[0.9.0]: https://github.com/circulardrives/cdi-grading-tool/releases/tag/v0.9.0

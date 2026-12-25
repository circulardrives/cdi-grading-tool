# Hardware and grading test plan

Run from a checkout with the development and API extras installed. No physical drives are required for automated tests.

```sh
python -m pytest -q --no-cov tests/test_drive_evidence.py tests/test_config_thresholds.py tests/test_scoring.py tests/test_devices.py tests/test_grading_profiles.py tests/test_revert_standard_regression.py tests/test_revert_output.py tests/test_formatter.py tests/test_reporter.py
```

## Acceptance matrix

| Issue | Fixture or procedure | Pass criteria |
|---|---|---|
| #170 | Replay NVMe CCTT at 0, 1, 59, 60, 199, 274, 599, 600, 986 minutes with otherwise clean metrics on both profiles. Repeat with current over-temperature, Critical Warning bit 1, a custom band edge and a zero hard limit. | A, B, B, C, C, C, C, D, D. Current faults always fail. Custom limits take effect and malformed bands fail before scanning. |
| #161 | Compare Intel SSDSC2BA012T4 at 38,369 hours with a consumer SSD of equal age. Vary the explicit class and the name of ATA attribute 175. | Enterprise A, consumer B. An explicit class wins. The reason appears in JSON and reports. An unrelated attribute 175 does not imply enterprise. |
| #116 | In the graduated profile replay SCSI grown defect and uncorrected error pairs (13,6), (31,0), (19,11), (49,0). Run the boundary and multi-factor fixtures. | Four C grades, no instant failures. The worst attribute wins until three independent C-or-worse attributes cause a one-grade escalation. |
| #124 | Replay the ATA HDD and SSD defect band cases, NVMe error and wear logs, no-response and locked fixtures. Check the existing ATA wear policy expected failures separately. | Graduated defects cover A through F. A missing counter is never healthy by default. Locked and unreadable devices remain ungraded. Document unresolved wear policy separately. |
| #150 | Simulate SAT, USB and NVMe bridges, two MegaRAID slots on one bus, cciss and Areca types, an unknown bus and a bridge hiding SMART status. | Commands retain the reported type and slot. Records remain separate. No controller-wide TUR is sent. Unreadable devices remain visible as ungraded. No blind probing of unknown controller slots. |
| #151 | Replay ATA and SCSI success, abort, active, and failed self-test results. | Completed failures contribute to grading. Active, successful and aborted entries never create false failures. |
| #154 | Replay TCG locked and unlocked states and NVMe sanitize logs in raw and decoded JSON forms. Include missing evidence, never sanitized, in-progress, failed, successful and subsequent-write states. | Active locks block grading. Erase evidence is available only after reported success with a Global Data Erased indication. No lock, erase or sanitize commands run. |
| #155 | Compare HPE MO0400JFFCF at HPD7 and HPD8 and a malformed custom rule. | Only HPD7 flags. The advisory URL and severity appear in JSON, CSV and HTML. Invalid rules are rejected. |
| #156 | Replay host-aware, host-managed, device-managed, WD40EFAX and an unmatched model. Compare with Linux queue/zoned on a known zoned drive. | Show the reported zone mode or a known SMR match. Leave other recording methods unknown. |
| #145 | Export a mixed drive batch to JSON, YAML, CSV and HTML through both profiles. Repeat with stored grades. | Fresh outputs agree on every final grade and warning. Saved results retain the original grading. CSV columns are shared within each category. |

## Physical bench validation to run before sign-off

Use authorized test media with known serials, known defect counts and independently captured baseline logs. Never create damage, heat, security locks or erase operations to manufacture a test case. For each device, record the commit, kernel, tool versions, controller and firmware, grading profile, configuration and UTC time. Keep original logs private.

1. Inventory a direct ATA HDD and SSD with existing nonzero SMART counters, a SAS drive and an NVMe drive. Compare read-only smartctl output and the NVMe health log with the CLI and API under the same profile.
2. Repeat through a supported USB bridge and an HBA with two known slots. Check serial, slot, SMART status, counters and every incomplete-evidence flag against direct measurements. If a controller is absent from discovery, record it as unsupported.
3. With a pre-locked test drive, a pre-sanitized NVMe device and a zoned disk, compare the optional read-only probe output to the report. Repeat without optional tools and check that missing evidence stays unknown.
4. Run with mock inputs on a machine without hardware access and verify the same stored evidence without probing the host. Compare dashboard details with exported JSON, HTML, PDF and CSV. Record failures with redacted fixtures.

### MegaRAID physical-drive check

On Linux, compare the controller's read-only physical and virtual drive inventories with `smartctl --scan-open -j`. Record physical device IDs separately from enclosure slot numbers. A RAID1 mirror with two physical targets and one logical volume should yield two physical results. Check serials, transport selectors, SMART availability and warning flags in JSON, CSV and HTML. The volume may be excluded only when the driver, logical channel and physical targets on that host are confirmed. An unknown topology must remain visible.

When the controller exposes drives through SCSI, repeat with `cdi-health scan --ignore-nvme -o json` on a system without nvme-cli. Verify that the controller members remain visible while direct NVMe devices are excluded. For missing critical counters, check the configured cap and `PASSTHROUGH_INCOMPLETE`. An unreadable SMART status must remain ungraded. Do not issue self-tests to a shared controller path.

Treat any identity mismatch, false clean result, incorrect certification, silent device omission or false erase claim as a blocker. Record skipped hardware combinations explicitly.

# Technician workflows

See the [test plan](QA-next.md) for acceptance criteria. The dashboard uses Bun 1.5.0. Install the API with `pip install -e '.[dev,api]'` for development. Deploy the same version on the controller and remote benches.

## History and inventory

Stop the API and back up its entire data directory before upgrading. On first startup the API imports valid history JSON files into `scan-history/history.sqlite3`. Check the logs for malformed files. Back up the new database before any downgrade. Older versions cannot read new SQLite scans. The machine registry and its credentials stay in their existing private file.

Search Inventory by serial or barcode, choose two saved observations to compare, or select a batch to assign workflow, disposition, notes or location. Assign asset tags individually. Disposition records a decision and never initiates an erase, disposal or sale. Label output is a print preview or ZPL file. Charts count observations, including retests. Mock inventory is separate from live inventory.

Retention is unlimited by default. A positive `CDI_HEALTH_HISTORY_MAX_SCANS` removes older snapshots after each new scan for the same bench and mode. Deleting or expiring a scan also removes its legacy JSON copy. The last matching scan's removal retires the associated inventory fields. Keep independent backups.

Use `GET /api/v1/inventory` for JSON, `/api/v1/inventory/export` for CSV, `/api/v1/inventory/timeline?serial=...` for one drive and `/api/v1/inventory/analytics` for trends. Set `mock=true` for sample data. Schedule a pull from the export endpoint in the receiving ERP system if needed.

## CLI and self-tests

```sh
cdi-health scan --mock-data src/cdi_health/mock_data -o json > scan.json
cdi-health report --from scan.json --format html --output-file saved.html
```

`scan --fail-on F` exits 2 on a failed grade, `--fail-on ungraded` exits 3 for an ungraded drive and `--fail-on any` checks both with failure taking precedence. The output is unchanged. Without the flag a successful scan exits 0. Tool failures return 1. Invalid arguments or configuration can also return 2, so check stderr.

An explicit whole disk such as `/dev/sdb` uses smartctl for short or extended tests. Use `selftest --device /dev/sdb --status` for a read-only check. Recheck the serial and path after any hot swap. On approved test media use `--type short --wait`, `--type extended --wait` or `--abort` with that device. Omitting a device still starts only eligible NVMe tests. USB bridges and RAID slots can expose grading data without providing a separately addressable test target. Never infer a slot from a bus path.

## Central operator access

The controller pulls scans from registered benches. Each bench continues to enforce its own API token. For named operators on the controller, point `CDI_HEALTH_USERS_FILE` at a private JSON file readable only by the service account (mode 0600). Map each name to an object with `role` and `token`. Generate independent secrets, for example with `openssl rand -hex 32` for each user. Keep secrets out of source control, report directories, URLs and browser storage. Use authenticated TLS for traffic outside a trusted local network. Restart after editing the file. The file replaces the shared token and cannot be combined with no-auth mode.

| Role | Access |
|---|---|
| technician | View inventory and history, run scans and tests, edit dispositions and produce reports |
| supervisor | Technician access plus discovery, audit review and signed certificate downloads |
| admin | Supervisor access plus managing machines and deleting history |

Each request uses `X-API-Token`. The bundled proxy injects a single server-side token. Everyone using that proxy shares the same authority and audit identity. For individual attribution, use separate authenticated proxies or a trusted gateway that replaces the incoming header with the correct per-user token. Restrict access to the proxy itself. No built-in browser login flow is provided.

`GET /api/v1/audit?limit=100` returns the newest operator actions. The local audit database records requests and HTTP outcomes including authorization denials by known users. An accepted self-test job can still fail later. Review the job result separately. The log is local and mutable by host administrators.

## Grading certificates

Enable named operators and set `CDI_HEALTH_SIGNING_KEY` to the absolute path of a private, unencrypted Ed25519 PEM key readable only by the service account. Keep this key outside the data and report directories. Distribute its public key independently. For a new station, create the key once in a fresh protected directory.

```sh
umask 077
openssl genpkey -algorithm Ed25519 -out station.pem
openssl pkey -in station.pem -pubout -out station-public.pem
```

Download signed batch JSON from a saved live scan or `GET /api/v1/history/{scan_id}/certificate`. Signing needs the original tool version and threshold digest, so legacy and demo scans are excluded. The signed payload covers the stored scan including recorded grades, station ID, issuer and issuance time. It authenticates the controller's record. It cannot prove physical identity, erase data, or certify a remote host's measurements independently.

```sh
cdi-health verify certificate.json --public-key station-public.pem
```

Verify against the trusted public key, even when a printed QR digest matches. Signature or format failure returns 1. Keep certificates private because they include drive identifiers.

## Optional automation

Set `CDI_HEALTH_HOTPLUG=1` on a Linux host with udev access. A burst of whole-disk add/remove events schedules one full local refresh after a quiet second. Busy hardware causes a retry. A server configured for mock data never starts the monitor. The dashboard listens to `GET /api/v1/events` using server-sent events. Removals invalidate pending local test selections. The stream provides live notifications without durable replay. Use inventory to reconcile after reconnecting.

Set `CDI_HEALTH_WEBHOOK_URL` to an operator-controlled HTTPS endpoint and `CDI_HEALTH_WEBHOOK_SECRET` to a separate high-entropy secret of at least 32 bytes. Live events include `scan.completed`, `drive.graded` and `disposition.changed`. They may contain serials and operator names. Route only to an approved receiver. The body contains `id`, `at`, `event` and `data`. Verify the exact body bytes against `X-CDI-Signature` (prefix `sha256=` followed by lowercase HMAC-SHA256 hex). Reject stale events and deduplicate IDs. Delivery uses a bounded in-memory queue with up to three attempts and no redirects. Overflow or process shutdown can drop notifications. Use CSV or JSON inventory for reconciliation.

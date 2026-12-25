# CDI Health — Storage Device Grading Toolkit

Open-source toolkit from the **Circular Drive Initiative** for scanning storage devices, computing **0–100 health scores** with **A–F grades**, and producing **offline HTML/PDF reports** and **CSV exports** suitable for reuse and circularity programs.

Supports **ATA/SATA**, **NVMe**, and **SCSI/SAS** on Linux with `smartctl`, `nvme-cli`, and related tools.

#### Operating systems

[linux](https://www.debian.com)
[linux](https://www.ubuntu.com)

#### Python

[python](https://www.python.org)

---

## Highlights


| Area              | What you get                                                                                                                                                                                                                                                                  |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Drive classes** | Rules and reports are organized by **SATA HDD**, **SAS HDD**, **SATA SSD**, **SAS SSD**, and **NVMe SSD**                                                                                                                                                                     |
| **Health spec**   | Main repository spec: [docs/CDI_HEALTH_SPEC.md](docs/CDI_HEALTH_SPEC.md), including hard fail-gates, thresholds, telemetry-only fields, and openSeaChest workflow guidance                                                                                                    |
| **HDD grading** | The default `abcdf` profile grades SATA and SAS defects in bands. The `binary` profile uses the configurable HDD deduction curve and failure thresholds. |
| **NVMe**          | Health from log **02h**; critical warning, media/data-integrity errors, failed self-tests, percentage used, and spare threshold feed scoring. Optional **OCP** log **C0h** is extended telemetry                                                                              |
| **Reports**       | **HTML** (offline search, grade filters and drive evidence) and **PDF**; **CSV** (`report --format csv`) with the same advanced columns for Excel/sorting; NVMe **Advanced** view splits **health log 02h** into numeric columns plus optional full JSON and **OCP on NVMe only** |
| **CLI**           | `scan`, `report`, `selftest` (NVMe, direct ATA/SAS), `verify`; YAML thresholds, mock data for CI                                                                                                                                                                                               |
| **API**           | Optional FastAPI backend for technician dashboards (`cdi-health-api`)                                                                                                                                                                                                         |
| **Dashboard**     | Vite + React technician console; run via **Docker Compose**, published **GHCR** images on release, or local **bun** dev                                                                                                                                                        |


---

## Requirements

- **OS:** Linux (x86_64), privileged access to block devices for real hardware scans
- **Python:** 3.10+

### Required tools (grading hosts)

CDI Health needs three storage diagnostic tools on the host:

| Tool | Apt package | Provides |
| ---- | ----------- | -------- |
| **smartmontools** | `smartmontools` | `smartctl` (ATA/SATA/SAS SMART) |
| **nvme-cli** | `nvme-cli` | `nvme` (NVMe logs, self-tests, OCP plugin) |
| **OpenSeaChest** | `openseachest` | `openSeaChest_Basics`, `openSeaChest_SMART` (ATA extras) |

When you install the release `.deb` with apt, **smartmontools** and **nvme-cli** are hard **Depends** and **openseachest** is a **Recommends** — apt pulls them in automatically on supported releases (enable the **universe** component on Ubuntu).

**SCSI/SAS:** also install `sg3-utils` (suggested by the package; e.g. `sg_map26`, `sg_turs`).

**Optional**

- **OCP NVMe extended SMART (C0h):** `nvme-cli` **2.10+** with the OCP plugin (`nvme ocp smart-add-log`). Distro packages may be older; use `scripts/install-host-dependencies.sh --build-nvme-cli` if needed.
- **PDF reports:** WeasyPrint. The Docker API image includes it. From a source checkout: `pip install -e '.[pdf]'`; on a `.deb` install: `sudo /opt/cdi-health/venv/bin/pip install 'weasyprint>=60'`. Pass `--with-pdf` to the host dependency script for the OS libraries.
- **OpenSeaChest on older distros:** not in default apt on **Ubuntu 22.04** or **Debian Bookworm** — run `sudo ./scripts/install-host-dependencies.sh` to install from the [Seagate GitHub release](https://github.com/Seagate/openSeaChest/releases).

---

## Installation

Choose the path that matches your goal:

| Goal | Method |
| ---- | ------ |
| **Try the dashboard** | [Docker](#docker-technician-dashboard) — `./scripts/docker-up.sh` |
| **Live scans** from laptop UI → remote bench | `./scripts/docker-up.sh --bench <ip>` |
| **Real drive scans** on a grading bench | [`.deb` package](#debianubuntu-deb--for-grading-benches-with-real-drives-cli--api) |
| **Develop** or patch the codebase | [From source](#from-source) |

### Docker (technician dashboard)

Requires [Docker](https://docs.docker.com/get-docker/) with Compose v2. No Python, bun, or npm.

```shell
git clone https://github.com/circulardrives/cdi-grading-tool.git
cd cdi-grading-tool
./scripts/docker-up.sh
```

Open http://127.0.0.1:3000 — turn on **Settings → Demo mode → Show sample drives** for fixtures.

```shell
./scripts/docker-up.sh --bench 192.168.0.74   # proxy UI to a remote grading bench
./scripts/docker-up.sh --build               # build images from this clone
./scripts/docker-up.sh down                  # stop
./scripts/docker-up.sh reset                 # stop + clear cached scans
```

Images default to GHCR **`latest`** (`CDI_VERSION=<semver>` to pin). Multi-arch: `ghcr.io/circulardrives/cdi-health-api` and `…/cdi-health-dashboard`.

Full options: [Technician deployment](docs/TECHNICIAN_DEPLOYMENT.md) · [Team testing](docs/TEAM_TESTING.md).

**Not on PyPI.** CDI Health is not published there, so do not `pip install cdi-health`: that name does not belong to this project. Use the release `.deb`, the Docker images, or a source checkout.

**From source**

```shell
git clone https://github.com/circulardrives/cdi-grading-tool.git
cd cdi-grading-tool
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
# optional: dev tools, API server, PDF
pip install -e .[dev,api]
```

**Debian/Ubuntu `.deb`** — for **grading benches** with real drives (CLI + API)

Prebuilt packages are on [GitHub Releases](https://github.com/circulardrives/cdi-grading-tool/releases).

### Install on a new host

On a fresh Debian/Ubuntu bench (e.g. `jm@192.168.0.54`), download the `.deb` and let **apt** install CDI Health plus host tools:

```shell
# Enable universe on Ubuntu if needed: sudo add-apt-repository universe

# Resolve the latest release tag (or set VERSION=<x.y.z> to pin one from the Releases page)
VERSION=$(curl -fsSL https://api.github.com/repos/circulardrives/cdi-grading-tool/releases/latest \
  | sed -n 's/.*"tag_name": *"v\{0,1\}\([^"]*\)".*/\1/p')
wget "https://github.com/circulardrives/cdi-grading-tool/releases/download/v${VERSION}/cdi-health_${VERSION}_all.deb"
sudo apt update
sudo apt install "./cdi-health_${VERSION}_all.deb"
```

Each release also publishes `SHA256SUMS` (verify with `sha256sum --ignore-missing -c SHA256SUMS`) and GitHub build-provenance attestations (`gh attestation verify cdi-health_${VERSION}_all.deb --repo circulardrives/cdi-grading-tool`).

`apt install ./cdi-health_*.deb` resolves package dependencies and installs:

- **`python3`** and **`python3-venv`** — venv + API dependencies installed from PyPI at package install time (network access required; see [offline installs](docs/TECHNICIAN_DEPLOYMENT.md#option-b--install-from-deb))
- **`smartmontools`** — `smartctl`
- **`nvme-cli`** — `nvme`
- **`openseachest`** — OpenSeaChest utilities (when the package exists in your apt sources; **Recommends**)

Optional **SAS/SCSI** support: `sudo apt install sg3-utils`

**Ubuntu 22.04 / Debian Bookworm:** `openseachest` is not in default repos. Either enable [Debian bookworm-backports](https://backports.debian.org/) or run the fallback script before or after the `.deb`:

```shell
git clone https://github.com/circulardrives/cdi-grading-tool.git
cd cdi-grading-tool
sudo ./scripts/install-host-dependencies.sh    # Seagate OpenSeaChest + apt tools
sudo apt install ./cdi-health_*_all.deb
```

For latest Seagate OpenSeaChest or a newer **nvme-cli** with OCP support when apt is stale:

```shell
sudo ./scripts/install-host-dependencies.sh --latest-openseachest --build-nvme-cli
```

**Enable the local API** (optional, for dashboards and LAN discovery):

```shell
sudo systemctl enable --now cdi-health-api
curl -s http://127.0.0.1:8844/api/v1/health
```

To appear in **Discover** from a technician laptop running Docker, bind the API on the lab network with the shipped drop-in (the API refuses non-loopback binds without a token):

```shell
sudo install -m 600 -o root -g root /usr/share/cdi-health/examples/cdi-health-api.env.example /etc/default/cdi-health-api
# edit /etc/default/cdi-health-api — set CDI_HEALTH_API_TOKEN (e.g. openssl rand -hex 32)
sudo mkdir -p /etc/systemd/system/cdi-health-api.service.d
sudo cp /usr/share/cdi-health/examples/systemd/cdi-health-api.service.d/lan.conf \
  /etc/systemd/system/cdi-health-api.service.d/lan.conf
sudo systemctl daemon-reload && sudo systemctl restart cdi-health-api
```

Use only on trusted lab networks.

**Upgrades and removal:** `apt install ./cdi-health_<new>_all.deb` rebuilds the venv and restarts `cdi-health-api` if it is running. `apt remove cdi-health` stops and disables the service and deletes the venv (scan state in `/var/lib/cdi-health` is kept). The install fails loudly if the venv or its dependencies cannot be installed.

**Verify grading:**

```shell
cdi-health --version
sudo cdi-health scan
```

Layout: **`/usr/local/bin/cdi-health`** and **`/usr/local/bin/cdi-health-api`**; Python venv under **`/opt/cdi-health/venv`** (created at install); systemd unit **`cdi-health-api.service`**; LAN drop-in and env examples under **`/usr/share/cdi-health/examples/`**. See [Technician deployment](docs/TECHNICIAN_DEPLOYMENT.md) for dashboard and sudoers options.

---

## Quick start

**Real hardware:** run `scan` / `report` **without** `--mock-data` or `--mock-file` so the tool probes live block devices (use `sudo` when the account cannot read SMART/NVMe logs).

**Mock / CI:** pass `--mock-data path/to/mock_data` or `--mock-file path/to/fixture.json` so no hardware or elevated access is required.

```shell
# Fleet scan — detailed table (default)
sudo cdi-health scan

# One device, compact table
sudo cdi-health scan --device /dev/nvme0 --no-details

# JSON for scripting
sudo cdi-health scan -o json

# HTML report (mock-friendly, no hardware)
cdi-health report --format html --mock-data src/cdi_health/mock_data

# NVMe self-tests (requires nvme-cli)
sudo cdi-health selftest
```

Custom thresholds:

```shell
sudo cdi-health scan --config /path/to/thresholds.yaml
```

Default thresholds live in `[src/cdi_health/config/thresholds.yaml](src/cdi_health/config/thresholds.yaml)`.

---

## Health scoring (summary)

The source of truth is the main-repo **[CDI Health Specification](docs/CDI_HEALTH_SPEC.md)**. It is organized by drive class:

- **SATA HDD:** SMART status, reallocated sectors, pending sectors, offline uncorrectable sectors, and temperature.
- **SAS HDD:** SMART status, grown defects, combined uncorrected read/write/verify errors, and temperature.
- **SATA SSD:** SMART status, normalized wear/percentage-used data when available, uncorrectable errors, and temperature.
- **SAS SSD:** SMART status, normalized endurance data when available, SCSI uncorrected errors, and temperature.
- **NVMe SSD:** SMART / Health Information log 02h, including critical warning, percentage used, available spare threshold, media/data-integrity errors, temperature, and self-test results.

**Grades:** A 90–100 · B 75–89 · C 60–74 · D 40–59 · F 0–39. Critical health signals are hard fail-gates and produce **F / score 0** regardless of remaining numeric score. POH, non-medium errors, CRC errors, OCP C0h, and many lifetime counters are reported as telemetry unless the spec defines a direct grading rule.

---

## HTML, PDF, and CSV reports

```shell
sudo cdi-health report --format html --output-file report.html
sudo cdi-health report --format pdf --output-file report.pdf   # needs weasyprint
cdi-health report --format csv --output-file report.csv --mock-data src/cdi_health/mock_data
```

**CSV** is UTF-8 with BOM (Excel-friendly). The first column is **Report category**; headers are the **union** of all advanced columns (NVMe health-log fields appear as their own sortable columns). Cells are empty where a column does not apply to that drive category.

**HTML** opens as a single offline file with embedded fonts, styles and scripts. It shows all drives by default. Select a grade to filter the table, search by serial, model or host, or choose a drive type when several are present. **Evidence** shows the recorded grade details and deductions. **Advanced** adds SMART attributes and NVMe log viewers. **Print all** includes the full drive list and evidence even when filters are active.

The export preserves the results at generation time. Generate a new file to include a later scan. To refresh the packaged dashboard theme and fonts after a design change, install the dashboard dependencies and run `python scripts/sync_report_assets.py` from the repository root.

---

## CLI overview


| Command               | Purpose                                                                                                      |
| --------------------- | ------------------------------------------------------------------------------------------------------------ |
| `cdi-health scan`     | Table / JSON / CSV / YAML; `--device`, `--details` / `--no-details`, `--ignore-`*, `--mock-data`, `--config` |
| `cdi-health report`   | `--format html`, `pdf`, or `csv`; `--output-file`; same discovery flags as scan                              |
| `cdi-health selftest` | NVMe and explicit ATA/SAS short/extended tests, `--status`, `--wait`, `--abort`                                                   |


Full options: `cdi-health --help` and `cdi-health <command> --help`.

### Scan: options (reference)

```text
  -o, --output            table | json | csv | yaml
  --details, --no-details detailed vs basic columns (table only; default --details)
  --device PATH           filter to one scanned device (NVMe namespace/controller aliases)
  --config FILE           YAML thresholds
  --mock-data / --mock-file   development & CI without hardware
```

### Technician workflows

[Set up inventory, automation, named users and signed certificates](docs/TECHNICIAN_WORKFLOWS.md). Back up the data directory before the first startup. The API imports legacy scan history into SQLite. Try `cdi-health report --from scan.json --format html` to render a recorded scan offline. Use `scan --fail-on any` for batch automation.

### Self-test (NVMe, ATA and SAS)

Short tests are default; extended tests can run a long time. Requires `nvme` in `PATH`.

```shell
sudo cdi-health selftest --device /dev/nvme0 --status
sudo cdi-health selftest --wait
```

For ATA/SAS use a specific whole disk such as `cdi-health selftest --device /dev/sdb --status`. Omitting the path when starting a test still selects NVMe controllers only.

**Self-tests use live drives.** Running `selftest` again starts tests on idle controllers, including drives with completed tests. Use `selftest --device /dev/nvme0 --status` to inspect history. A failed, aborted or unconfirmed test makes `--wait` exit 1. Mock flags and protocol filters are rejected. Dashboard Demo mode disables live self-test controls, and a server configured with mock data blocks self-test requests.

---

## Local API (optional)

Technician dashboards can use the bundled FastAPI app.

```shell
pip install -e .[api]
sudo cdi-health-api --host 127.0.0.1 --port 8844
```

Optional: `--api-token …` and header `X-API-Token`. Endpoints include `/api/v1/scan`, `/api/v1/devices`, `/api/v1/reports`, `/api/v1/selftests`, `/api/v1/jobs`. See [docs/DASHBOARD_API.md](docs/DASHBOARD_API.md).

---

## Technician dashboard

Browser-based **grading console** for bench technicians: **Fleet Status**, **Hosts**, **Discover**, **Scan**, **Drive Health**, **Health Reports**, **Inventory**, and **Self-tests**. Source lives in `dashboard/` (Vite + React + shadcn/ui monorepo, managed with **Bun 1.5.0**).

The dashboard is **separate from the `.deb` package**. Install `.deb` on grading benches; run the UI via **Docker/GHCR `latest`** on a technician laptop.

### Run with Docker

```shell
./scripts/docker-up.sh                              # pull latest + start
./scripts/docker-up.sh --bench 192.168.0.74          # live scans on one bench
./scripts/docker-up.sh reset                        # clear cached scans
```

See [Team testing](docs/TEAM_TESTING.md) and [Technician deployment](docs/TECHNICIAN_DEPLOYMENT.md).

### Local development (bun)

Requires [bun](https://bun.sh) 1.3+.

**All-in-one mock (no hardware):**

```shell
./scripts/start-local-mock.sh
```

Opens API + dashboard with mock fixtures at http://127.0.0.1:3000 (API on `:8844`).

**Manual local dev:**

```shell
cd dashboard
cp apps/web/.env.example apps/web/.env.local
bun install
bun run dev
```

Start `cdi-health-api` separately (or use the mock launcher above). Live scans are the default; turn on **Show sample drives** in Settings for demos.

**Remote grading host** (laptop UI → bench API):

```shell
cd dashboard
cp apps/web/.env.example apps/web/.env.local
# edit apps/web/.env.local, for example:
#   VITE_CDI_API_PROXY_TARGET=http://192.168.0.54:8844
#   VITE_CDI_API_TOKEN=<token if API auth is enabled>
#   VITE_CDI_DISCOVER_SUBNET=192.168.0.0/24   # cross-subnet LAN discovery
bun install && bun run dev
```

**Production build:**

```shell
cd dashboard && bun install && bun run build
bun run start   # serves built assets (default http://127.0.0.1:3000)
```

API reference: [docs/DASHBOARD_API.md](docs/DASHBOARD_API.md). Systemd and sudoers: [docs/TECHNICIAN_DEPLOYMENT.md](docs/TECHNICIAN_DEPLOYMENT.md). More detail: [dashboard/README.md](dashboard/README.md).

---

## Documentation


| Doc                                                                                                          | Contents                                                                                                                                                                                                         |
| ------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **[CDI Health Specification](docs/CDI_HEALTH_SPEC.md)**                                                      | Main health spec organized by SATA HDD, SAS HDD, SATA SSD, SAS SSD, and NVMe SSD; includes scoring, hard fail-gates, thresholds, telemetry-only fields, certification, reports, and diagnostic workflow guidance |
| **[Datacenter NVMe SSD Specification v2.7](docs/Datacenter%20NVMe%20SSD%20Specification%20v2.7%20Final.md)** | Local copy; authoritative **[OCP PDF](https://www.opencompute.org/documents/datacenter-nvme-ssd-specification-v2-7-final-pdf-1)**                                                                                |
| **[Development](DEVELOPMENT.md)**                                                                            | Style, pytest, workflow                                                                                                                                                                                          |
| **[Dashboard API](docs/DASHBOARD_API.md)**                                                                     | REST endpoints for the technician UI                                                                                                                                                                             |
| **[Testing](TESTING.md)**                                                                                    | Manual/hardware QA with mock data and real devices                                                                                                                                                               |
| **[Contributing](CONTRIBUTING.md)**                                                                          | Contributions                                                                                                                                                                                                    |
| **[Technician deployment](docs/TECHNICIAN_DEPLOYMENT.md)**                                                   | Docker Compose, GHCR `latest`, `.deb`, git + systemd, dashboard, troubleshooting                                                                                                                                |
| **[Team testing](docs/TEAM_TESTING.md)**                                                                     | End-to-end validation: bench `.deb` + laptop Docker, LAN discover, live scans                                                                                                                                     |


---

## Features

- Multi-protocol scanning and grading
- Configurable YAML thresholds
- Mock JSON fixtures for development and CI
- NVMe self-test integration
- Offline HTML/PDF reports with CDI branding; CSV export with advanced columns
- Optional REST API and technician dashboard (Docker, GHCR, or bun)
- Detailed spec documentation aligned with implementation

---

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

---

## License

Apache License 2.0 — see [LICENSE](LICENSE).

---

## Acknowledgments

Circular Drive Initiative; contributors; **smartmontools**, **nvme-cli**, **openSeaChest**, and the wider open-source ecosystem.

---

## Contact

- Nick Hayhurst — [nick.hayhurst@interactdc.com](mailto:nick.hayhurst@interactdc.com)
- Jonmichael Hands — [jm@circulardrives.org](mailto:jm@circulardrives.org)

**Repository:** [github.com/circulardrives/cdi-grading-tool](https://github.com/circulardrives/cdi-grading-tool)

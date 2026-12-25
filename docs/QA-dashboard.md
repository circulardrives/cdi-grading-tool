# Technician dashboard acceptance plan

## Automated checks

From `dashboard/`, use Bun 1.5.0.

```sh
bun install --frozen-lockfile
bun run test
bun run lint
bun run typecheck
bun run build
```

The Bun tests check batch and single-record payloads, serial ambiguity, missing measurements, printer command escaping, certificate download identity, SMART and NVMe target selection, stale test results, demo safeguards and saved report matching. The migration, HTTP authentication, signature verification and hardware adapters also need the server tests.

## Manual setup

Start the matching API in a disposable history directory and run `bun run dev`. Start with sample scans. Use a separate isolated lab for live hardware tests. Configure the dashboard proxy with the appropriate operator token on the server. Do not paste tokens into browser URLs. Record the commit, browser, operating system, bench and fixture revisions for each run. Retain anonymized screenshots and scan IDs for failures.

Prepare two named benches with multiple scans of the same serial. Include a changed grade, missing metrics, a duplicate serial on two slots, a previously ungraded drive, and a sample scan reusing a real serial. Include more than 50 serials for paging and more than 100 scans of one serial to exercise timeline pagination.

## Manual cases

| Area | Procedure | Expected result |
| --- | --- | --- |
| Inventory and search (#142, #146) | Open Inventory. Enter a barcode and press Enter. Search a partial serial, tag, model and location. Page forward, open a serial and return. Reload. | One latest record per usable serial. Filters and page survive navigation. Duplicate conflicts are flagged. Blank and placeholder serials stay out. |
| Drive timeline and retest (#44, #146) | Open History & inventory from drive details. Load older scans and compare two records from different benches and profiles. Reverse their order. Open an original scan. | Newest first. Grade and metric changes reflect the two chosen scans. Missing values stay blank. Mixed profiles warn. Reversed dates require a correction. Duplicate serials disable comparisons. |
| Disposition and workflow (#42, #43, #45, #147) | Edit a drive, assign an asset tag and location, clear a note, and reload. Select two drives and set their workflow and disposition. Leave location blank. Try an empty operator, a duplicate tag and an ambiguous serial. | Records persist. Bulk edits preserve untouched values. A named login supplies the recorded actor. Bad requests show errors without a success message. Inventory edits never send erase, scan or self-test commands. |
| Inventory export (#147, #159) | Filter by disposition and workflow, then export with multiple matching pages. Include fields beginning with a spreadsheet formula marker. | CSV includes all matching records, protected text fields, grades and metadata. Historical scan grades are unchanged. |
| Labels (#152) | In live inventory, select two unique drives and preview labels. Print at 4 × 2 inches and download ZPL for a 203 dpi printer. Include a tag containing a caret and tilde. Read both QR codes offline. | One label per drive. QR contains the exact serial. Text matches the preview. Control characters cannot issue printer commands. Labels are disabled for ambiguous and sample drives. |
| Trends (#157) | Compare Trends with all saved scans including retests and ungraded drives. Check an empty history. | Counts represent observations, including drives without serials. Only grade F contributes to failed totals. The graph shows the latest 30 active days. |
| Evidence (#150, #154–156, #161) | Open a drive with an advisory, a locked drive and a legacy scan missing security data. | Drive evidence shows the adapter, class rationale, recording and sanitize status when available. Missing evidence reads Unknown. Only HTTPS advisory links are actionable. |
| Hardware controls (#151) | On authorized test drives only, run a short SATA and an extended SAS test, stop one and view results. Check an unsupported disk, a partition and a shared RAID path. Toggle Demo mode while another start is queued. | Each accepted request names one whole disk or controller and the chosen bench. No start is sent for partitions or unresolved targets. Demo mode prevents new live starts. Already running tests continue. |
| Live refresh (#153) | With hot-plug enabled, insert and remove a lab drive. Watch the event stream and inventory in two sessions, then change disposition in one. | New scans and edits refresh the other session. Removal cancels pending starts on that bench. The dashboard never launches scans in response to events. No stream opens in Demo mode. |
| Certificates (#148) | On HTTPS or localhost as supervisor, open a live saved scan, issue a certificate, print its summary and download the signed JSON. Compare the QR digest with `shasum -a 256` on the download. Verify separately using the station public key. Retry with a technician, legacy scan and unconfigured key. | The digest matches the exact downloaded bytes. The signature is checked independently. Rejections leave history and ordinary reports usable. Without a secure browser context JSON download remains available and printing is disabled. |
| Demo and roles (#158) | Switch between live and Demo mode with overlapping serial numbers. Open the static demo separately. Try a write with a proxy token lacking permission. | Edits never cross modes. The static demo omits inventory and certificate controls. Access errors are visible. Browser requests and bundles never contain the proxy token. |
| Layout and keyboard (#145) | At phone and desktop widths, navigate filters, checkboxes and dialogs using Tab, Enter and Escape. Repeat in dark mode. | Focus remains visible. Horizontal tables scroll inside the card. Dialogs can be dismissed and the page remains usable. |

Record pass, fail or untested for each case. Physical printing, USB/RAID passthrough, hot-plug and live drive self-tests require their actual peripherals.

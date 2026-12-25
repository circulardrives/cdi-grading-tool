#
# Copyright (c) 2026 Circular Drive Initiative.
#
# This file is part of CDI Health.
# See https://github.com/circulardrives/cdi-grading-tool/ for further info.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""
Report Generator for CDI Health

Generates detailed HTML and PDF reports for device health.
"""

from __future__ import annotations

import base64
import csv
import html
import json
from collections import Counter
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

from cdi_health.classes.config import ThresholdConfig
from cdi_health.classes.formatter import grade_for_output
from cdi_health.classes.revert import csv_safe, flag_duplicate_serials, is_ungraded, score_bucket
from cdi_health.classes.scoring import HealthScoreCalculator


def _read_asset(name: str) -> str:
    """Load packaged assets for a self-contained report."""
    try:
        return (resources.files("cdi_health.assets") / name).read_text(encoding="utf-8")
    except Exception:
        alt = Path(__file__).resolve().parent.parent / "assets" / name
        if alt.is_file():
            return alt.read_text(encoding="utf-8")
        raise FileNotFoundError(f"CDI asset not found: {name}") from None


def _prepare_logo_svg(svg: str) -> str:
    """Strip XML declaration and tag the logo for styling."""
    s = svg.strip()
    if s.startswith("<?xml"):
        s = "\n".join(s.splitlines()[1:]).strip()
    return s.replace(
        "<svg ",
        '<svg class="brand-logo-svg" role="img" aria-label="Circular Drive Initiative logo" ',
        1,
    )


def _font_css() -> str:
    """Include the dashboard's Latin variable fonts and redistribution notices offline."""
    faces = []
    for font, family in (("source-sans-3", "Source Sans 3"), ("jetbrains-mono", "JetBrains Mono")):
        data = (resources.files("cdi_health.assets") / f"{font}.woff2").read_bytes()
        encoded = base64.b64encode(data).decode("ascii")
        faces.append(
            f"/* {family}\n{_read_asset(f'{font}-OFL.txt')} */\n"
            f"@font-face {{font-family:'{family}';font-weight:100 800;font-display:swap;"
            f"src:url(data:font/woff2;base64,{encoded}) format('woff2')}}"
        )
    return "\n".join(faces)


def _icon(path: str) -> str:
    return (
        '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        f'<path d="{path}"/></svg>'
    )


_GRADES = {"A": "Excellent", "B": "Good", "C": "Fair", "D": "Advisory", "F": "Failed", "U": "Ungraded"}


def _report_grade(device: dict) -> str:
    grade = str(device.get("final_grade") or device.get("health_grade") or "").upper()
    return grade if grade in _GRADES and not is_ungraded(device) else "U"


# Report categories in display order
_REPORT_TABS: tuple[tuple[str, str], ...] = (
    ("SATA HDD", "sata-hdd"),
    ("SAS HDD", "sas-hdd"),
    ("SATA SSD", "sata-ssd"),
    ("SAS SSD", "sas-ssd"),
    ("NVMe SSD", "nvme-ssd"),
)

# Advanced NVMe table: HTML column that renders modal trigger buttons (not CSV text).
_NVME_HTML_LOGS_HEADER = "NVMe · log viewers (OCP C0h)"

# Keys whose presence marks a device dict as already graded (e.g. a stored API scan).
_RECORDED_GRADE_KEYS = ("health_score", "health_grade", "final_grade")


def format_scan_time(value) -> str:
    """Render an ISO-8601 timestamp as ``YYYY-MM-DD HH:MM UTC`` (``—`` when missing)."""
    if value is None or value == "":
        return "—"
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class ReportGenerator:
    """Generate detailed HTML/PDF health reports."""

    def __init__(self, preserve_grades: bool = False, *, config: ThresholdConfig | None = None):
        """Initialize the report generator.

        :param preserve_grades: Render devices that already carry a recorded grade
            (``health_score`` / ``health_grade`` / ``final_grade``, e.g. saved API scans)
            as-is instead of re-scoring them with the current thresholds. Raw
            devices are still scored. The ``cdi-health report`` CLI leaves this off.
        """
        self.calculator = HealthScoreCalculator(config)
        self.preserve_grades = preserve_grades
        # Set per report: "Host" / "Scanned at" columns for multi-host (saved scan) reports.
        self.show_host_columns = False

    def generate_html(self, devices: list[dict], output_path: str, *, source_label: str | None = None) -> None:
        """
        Generate HTML report.

        :param devices: List of device dictionaries
        :param output_path: Output file path
        :param source_label: Optional "Source" line for the report header
        """
        enriched = self._prepare_devices(devices)
        html_content = self._generate_html_content(enriched, default_view="simple", source_label=source_label)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)

    def generate_csv(self, devices: list[dict], output_path: str) -> None:
        """
        Generate a single CSV with union of advanced columns (for spreadsheets / sorting).

        Rows include ``Report category`` plus all column headers used on any tab; cells are
        blank when a column does not apply to that device category.
        """
        enriched = self._prepare_devices(devices)
        by_category: dict[str, list[dict]] = {}
        for device in enriched:
            by_category.setdefault(device["report_category"], []).append(device)
        columns = {key: self._advanced_column_specs(key, group) for key, group in by_category.items()}
        json_columns = {key: self._nvme_csv_json_column_fns(key, group) for key, group in by_category.items()}
        headers = self._advanced_csv_headers(columns, json_columns)
        rows: list[dict[str, str]] = []
        for d in enriched:
            cat = d.get("report_category", "Other")
            specs = columns[cat]
            row = {h: "" for h in headers}
            row["Report category"] = str(cat)
            for spec in specs:
                h, fn, mode = self._spec_triple(spec)
                if mode == "html":
                    row[h] = ""
                    continue
                try:
                    val = fn(d)
                except Exception:
                    val = "—"
                if val is None:
                    val = "—"
                # #126: collapse "not applicable" / empty / N/A to the report-wide em dash
                text = str(val).strip()
                if text.casefold() in {"", "-", "—", "n/a", "na", "none", "not applicable", "not reported"}:
                    text = "—"
                row[h] = text
            for h, fn in json_columns[cat]:
                if h in row:
                    try:
                        row[h] = str(fn(d))
                    except Exception:
                        row[h] = ""
            rows.append({header: csv_safe(value) for header, value in row.items()})
        with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    def generate_pdf(self, devices: list[dict], output_path: str, *, source_label: str | None = None) -> None:
        """
        Generate PDF report.

        :param devices: List of device dictionaries
        :param output_path: Output file path
        :param source_label: Optional "Source" line for the report header
        """
        try:
            from weasyprint import HTML
        except ImportError:
            raise RuntimeError("PDF generation requires weasyprint. Install with: pip install weasyprint")

        enriched = self._prepare_devices(devices)
        # The simple view (score, grade, status, then each drive's evidence
        # card) is the one that fits a page. The advanced view hides all of
        # that and shows only the wide table, which runs off the paper after
        # the first four columns, so a PDF had no grades in it at all.
        html_content = self._generate_html_content(enriched, default_view="simple", source_label=source_label)
        HTML(string=html_content).write_pdf(output_path)

    def _prepare_devices(self, devices: list[dict]) -> list[dict]:
        """Enrich devices for rendering and decide whether host columns are shown."""
        enriched = self._enrich_devices(devices)
        self.show_host_columns = any(d.get("machine_name") for d in enriched)
        return enriched

    @staticmethod
    def _has_recorded_grade(device: dict) -> bool:
        return any(key in device for key in _RECORDED_GRADE_KEYS)

    def _enrich_devices(self, devices: list[dict]) -> list[dict]:
        """Add health scores, Revert §13/§15 fields, and grading rationale.

        With ``preserve_grades`` devices that already carry a recorded grade are
        kept as scored. Fill missing categories and flag conflicting legacy fields.
        """
        enriched = []
        rescored = []
        for device in devices:
            if self.preserve_grades and self._has_recorded_grade(device):
                d = dict(device)
                # Surface inconsistent pre-0.14.1 snapshots without changing the stored decision.
                grade = d.get("final_grade") or d.get("health_grade")
                if grade in ("A", "B", "C", "D", "F") and any(
                    d.get(legacy) is not None and current is not None and d[legacy] != current
                    for legacy, current in (
                        ("cdi_grade", grade),
                        ("cdi_certified", d.get("is_certified")),
                        ("cdi_eligible", d.get("revert_eligible")),
                    )
                ):
                    d["warning_flags"] = [*(d.get("warning_flags") or []), "CONFLICTING_RECORDED_GRADES"]
                if not d.get("report_category"):
                    d["report_category"] = self._device_report_category(d)
                enriched.append(d)
                continue
            d = grade_for_output(device, self.calculator)
            d["report_category"] = self._device_report_category(d)
            enriched.append(d)
            rescored.append(d)
        # Recorded devices already carry their own scan's duplicate-serial flags.
        flag_duplicate_serials(rescored)
        return enriched

    _score_bucket = staticmethod(score_bucket)

    @staticmethod
    def _device_report_category(device: dict) -> str:
        """Map a device to a report tab (SATA HDD, SAS HDD, …)."""
        proto = device.get("transport_protocol", "")
        media = device.get("media_type", "")
        link = str(device.get("interface_link", "")).upper()

        if proto == "NVMe":
            return "NVMe SSD"
        if proto == "ATA":
            return "SATA HDD" if media == "HDD" else "SATA SSD"
        if proto == "SCSI":
            if "SAS" in link:
                return "SAS HDD" if media == "HDD" else "SAS SSD"
            if "SATA" in link:
                return "SATA HDD" if media == "HDD" else "SATA SSD"
            return "SAS HDD" if media == "HDD" else "SAS SSD"
        return "Other"

    def _generate_html_content(
        self,
        devices: list[dict],
        default_view: str = "simple",
        source_label: str | None = None,
    ) -> str:
        """Generate HTML content for the report.

        :param default_view: ``simple`` (grading-focused) or ``advanced`` (full tables + raw fields).
        :param source_label: Optional "Source" line (where the device data came from).
        """
        timestamp = format_scan_time(datetime.now(timezone.utc))
        dv = default_view if default_view in ("simple", "advanced") else "simple"
        counts = Counter(self._score_bucket(d) for d in devices)
        categories = (*_REPORT_TABS, ("Other", "other"))
        by_cat: dict[str, list[dict]] = {label: [] for label, _ in categories}
        for device in devices:
            category = device.get("report_category")
            by_cat.get(category, by_cat["Other"]).append(device)

        options = []
        panels = []
        for label, slug in categories:
            group = by_cat[label]
            if group:
                options.append(f'<option value="{slug}">{label} ({len(group)})</option>')
            panels.append(self._category_panel(label, slug, group))

        category_filter = ""
        if len(options) > 1:
            category_filter = (
                '<select aria-label="Drive type" id="category"><option value="">All drive types</option>'
                + "".join(options)
                + "</select>"
            )
        logo = _prepare_logo_svg(_read_asset("CDILogo-01.svg")).replace("0 0 576 395.71", "0 0 220 395.71")
        source = f'<p class="source">Source: {html.escape(source_label)}</p>' if source_label else ""
        search = "Search serial, model or host" if self.show_host_columns else "Search serial or model"
        summary = self._render_summary_strip(
            len(devices), counts["healthy"], counts["warning"], counts["failed"], counts["ungraded"]
        )
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>CDI Health Report — {timestamp}</title>
    <style>
        {_font_css()}
        {_read_asset("report-theme.css")}
        {_read_asset("report.css")}
    </style>
</head>
<body data-view="{dv}">
    <header class="masthead">
        <div class="container topbar">
            <div class="brand">{logo}<div><strong>CDI Health</strong><small>Circular Drive Initiative</small></div></div>
            <div class="actions interactive">
                <button id="theme" aria-label="Dark mode" aria-pressed="false" title="Toggle dark mode">
                    {_icon("M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10Z")}
                </button>
                <button id="print" title="Print all drives and evidence">
                    {_icon("M6 9V3h12v6M6 17H3V9h18v8h-3M6 14h12v7H6zM17 11.5h1")} Print all
                </button>
            </div>
        </div>
    </header>
    <main class="container">
        <header class="heading">
            <div><h1>Health report</h1>{source}</div>
            <p>Generated {timestamp}</p>
        </header>
        <div class="overview">
            {self._grade_distribution(devices)}
            {summary}
        </div>
        <section class="inventory" aria-label="Drive inventory">
            <div class="toolbar interactive">
                <h2>Drives <span id="result-count" aria-live="polite">{len(devices)}</span></h2>
                <label class="search">
                    {_icon("M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM15 15l6 6")}
                    <input type="search" id="query" aria-label="{search}" placeholder="{search}">
                </label>
                {category_filter}
                <button id="reset" hidden>Clear filters</button>
                <div class="modes" role="group" aria-label="Report layout">
                    <button data-view="simple" aria-pressed="{str(dv == "simple").lower()}">Simple</button>
                    <button data-view="advanced" aria-pressed="{str(dv == "advanced").lower()}">Advanced</button>
                </div>
            </div>
            {"".join(panels)}
            <p class="empty" id="empty" {"hidden" if devices else ""}>{"No matching drives" if devices else "No drives in this report"}</p>
        </section>
        <footer>Generated by CDI Health Scanner · © {timestamp[:4]} Circular Drive Initiative</footer>
    </main>
    <dialog id="cdi-json-modal" aria-labelledby="dialog-title">
        <header><h2 id="dialog-title">Drive evidence</h2>
            <form method="dialog"><button aria-label="Close" autofocus>×</button></form>
        </header>
        <div class="dialog-body"></div>
    </dialog>
    <script>{_read_asset("report.js")}</script>
</body>
</html>"""

    @staticmethod
    def _grade_distribution(devices: list[dict]) -> str:
        counts = Counter(_report_grade(device) for device in devices)
        segments = []
        legend = []
        for grade, label in _GRADES.items():
            count = counts[grade]
            symbol = "?" if grade == "U" else grade
            if count:
                share = count / len(devices)
                text = f"{symbol} · {count}" if share >= 0.12 else symbol if share >= 0.05 else ""
                segments.append(f'<span class="tone-{grade}" style="flex:{count}">{text}</span>')
            legend.append(
                f'<button class="tone-{grade}" data-filter="{grade}" aria-pressed="false" '
                f'title="{label} · {count}" {"" if count else "disabled"}>'
                f'<span class="disc">{symbol}</span>{label} <b>{count}</b></button>'
            )
        return f"""<section class="distribution">
            <h2>Grade distribution</h2>
            <div class="bar" aria-hidden="true">{"".join(segments)}</div>
            <div class="legend" role="group" aria-label="Filter by grade">{"".join(legend)}</div>
        </section>"""

    @staticmethod
    def _spec_triple(spec: tuple) -> tuple[str, object, str]:
        if len(spec) >= 3:
            return spec[0], spec[1], spec[2]
        return spec[0], spec[1], "text"

    @staticmethod
    def _summary_card(label: str, value: int, variant: str = "") -> str:
        variant_class = f" {variant}" if variant else ""
        return (
            f'<div class="s-card{variant_class}">'
            f'<span class="s-label">{html.escape(label)}</span>'
            f'<span class="s-val">{value}</span>'
            f"</div>"
        )

    def _render_summary_strip(self, total: int, healthy: int, warning: int, failed: int, ungraded: int = 0) -> str:
        cards = [
            self._summary_card("Total devices", total),
            self._summary_card("Healthy", healthy, "s-ok"),
            self._summary_card("Warning", warning, "s-warn"),
            self._summary_card("At risk", failed, "s-bad"),
        ]
        if ungraded:
            cards.append(self._summary_card("Ungraded", ungraded))
        return f"""        <section class="summary">
            <h2>Health summary</h2><div class="summary-strip">{"".join(cards)}</div>
        </section>"""

    @staticmethod
    def _serial_label(device: dict) -> str:
        """Primary row key for offline reports (no /dev paths)."""
        s = str(device.get("serial_number", "") or "").strip()
        return s if s else "—"

    @staticmethod
    def _format_one_deduction(d) -> str:
        """
        Format a single deduction for display (#119).

        Graduated attribute bands show ``[grade X]`` (worst-attribute-wins),
        not a cosmetic ``[-N]`` that is never subtracted from the score.
        Non-band warnings/fail-gates keep real point values.
        """
        if hasattr(d, "reason") and hasattr(d, "points"):
            # ScoreDeduction.__str__ already prefers [grade X] when set.
            return str(d)
        if isinstance(d, dict):
            reason = d.get("reason") or "Deduction"
            attr_grade = d.get("attribute_grade")
            if attr_grade is not None:
                prefix = f"{reason}: {d['value']}" if d.get("value") is not None else reason
                return f"{prefix} [grade {attr_grade}]"
            if d.get("threshold") is not None:
                return f"{reason}: {d.get('value')} (threshold: {d['threshold']}) [-{d.get('points', 0)}]"
            points = d.get("points")
            if points is not None:
                return f"{reason} [-{points}]"
            return str(reason)
        return str(d)

    @staticmethod
    def _device_deductions(device: dict):
        """A drive's deductions, under whichever key its record carries them.

        Scoring output (``attach_explanation``, saved API scans) stores them as
        ``deductions``; ``health_deductions`` is the older table-formatter key.
        """
        return device.get("health_deductions") or device.get("deductions")

    def _format_deductions_short(self, deductions) -> str:
        """One-line summary for table cells."""
        if not deductions:
            return "—"
        return " | ".join(self._format_one_deduction(d) for d in deductions)

    @staticmethod
    def _iter_deduction_dicts(deductions) -> list[dict]:
        """Normalize ScoreDeduction objects or dicts for HTML evidence cards."""
        out: list[dict] = []
        if not deductions:
            return out
        for d in deductions:
            if hasattr(d, "reason") and hasattr(d, "points"):
                out.append(
                    {
                        "reason": d.reason,
                        "points": d.points,
                        "severity": getattr(d, "severity", "info"),
                        "field": getattr(d, "field", None),
                        "value": getattr(d, "value", None),
                        "threshold": getattr(d, "threshold", None),
                        "attribute_grade": getattr(d, "attribute_grade", None),
                    }
                )
            elif isinstance(d, dict):
                out.append(d)
        return out

    @staticmethod
    def _badge_html(text: str, variant: str) -> str:
        return f'<span class="badge badge--{html.escape(variant)}">{html.escape(text)}</span>'

    @staticmethod
    def _grade_badge(grade: str) -> str:
        label = "UNGRADED" if grade == "U" else f"Grade {grade}"
        symbol = "?" if grade == "U" else grade
        return f'<span class="disc tone-{grade}" aria-label="{label}" title="{label}">{symbol}</span>'

    def _status_badge(self, status: str, score: int | None = 0) -> str:
        status_text = str(status or "Unknown")
        if status_text.lower() == "ungraded" or score is None:
            return self._badge_html("Ungraded", "muted")
        try:
            value = int(score)
        except (TypeError, ValueError):
            return self._badge_html(status_text, "muted")
        if value >= 75:
            variant = "ok"
        elif value >= 40:
            variant = "warn"
        else:
            variant = "bad"
        return self._badge_html(status_text, variant)

    def _render_deduction_list(self, deductions, *, ungraded: bool = False) -> str:
        items = self._iter_deduction_dicts(deductions)
        if not items:
            if ungraded:
                # Nothing was evaluated; "within policy" would be a false claim.
                return '<p class="evidence-empty">Not graded — no deductions were evaluated.</p>'
            return '<p class="evidence-empty">No score deductions — metrics within policy.</p>'
        lis = []
        for item in items:
            sev = str(item.get("severity") or "info").lower()
            reason = html.escape(str(item.get("reason") or "Deduction"))
            points = item.get("points")
            attr_grade = item.get("attribute_grade")
            detail_bits = []
            if item.get("field"):
                detail_bits.append(f"field={item['field']}")
            if item.get("value") is not None:
                detail_bits.append(f"value={item['value']}")
            if item.get("threshold") is not None:
                detail_bits.append(f"threshold={item['threshold']}")
            # Graduated bands: show band grade, not a misleading point delta (#119).
            if attr_grade is not None:
                meta = f" (grade {html.escape(str(attr_grade))})"
            elif points is not None:
                meta = f" (−{html.escape(str(points))})"
            else:
                meta = ""
            detail = (
                f'<span class="deduction-meta">{html.escape(" · ".join(detail_bits))}</span>' if detail_bits else ""
            )
            lis.append(
                f'<li class="deduction deduction--{html.escape(sev)}">'
                f'<span class="deduction-sev">{html.escape(sev)}</span>'
                f'<span class="deduction-body"><strong>{reason}</strong>{meta}{detail}</span>'
                f"</li>"
            )
        return f'<ul class="deduction-list">{"".join(lis)}</ul>'

    def _evidence_card_html(self, device: dict) -> str:
        """Per-drive evidence card for simple view (certification rationale + deductions)."""
        score = device.get("health_score")
        grade = _report_grade(device)
        status = device.get("health_status", "Unknown")
        serial = self._serial_label(device)
        model = str(device.get("model_number") or "—")
        firmware = str(device.get("firmware_revision") or "—")
        certified = bool(device.get("is_certified"))
        rationale = str(device.get("certification_rationale") or "—")
        score_display = "—" if score is None else score
        score_for_badge = score if isinstance(score, int) else None
        ungraded = grade == "U"
        if ungraded:
            cert_badge = self._badge_html("Not graded", "muted")
        else:
            cert_badge = self._badge_html("Certified", "ok") if certified else self._badge_html("Not certified", "bad")
        flags = device.get("warning_flags") or []
        reasons = device.get("ungraded_reasons") or []
        extra_bits = []
        if not ungraded:
            defect = device.get("defect_grade")
            cap = device.get("age_cap_grade")
            if defect or cap:
                details = [
                    f"{name} {html.escape(str(value))}"
                    for name, value in (("Defect grade", defect), ("Age cap", cap), ("Final grade", grade))
                    if value
                ]
                extra_bits.append(
                    f'<div class="evidence-rationale"><h4>Grade details</h4><p>{" · ".join(details)}</p></div>'
                )
        if reasons:
            extra_bits.append(
                '<div class="evidence-rationale"><h4>Ungraded reasons</h4>'
                f"<p>{html.escape(' | '.join(str(r) for r in reasons))}</p></div>"
            )
        if flags:
            extra_bits.append(
                '<div class="evidence-rationale"><h4>Warning flags</h4>'
                f"<p>{html.escape(' | '.join(str(f) for f in flags))}</p></div>"
            )
        for label, getter in self._hardware_columns():
            value = getter(device)
            if value is not None and value not in ("unknown", ""):
                extra_bits.append(
                    f'<div class="evidence-rationale"><h4>{label}</h4><p>{html.escape(str(value))}</p></div>'
                )
        extra_html = "".join(extra_bits)
        host_sub = ""
        if self.show_host_columns and device.get("machine_name"):
            host_sub = f" · Host {html.escape(str(device.get('machine_name')))}"
        return f"""
            <article class="evidence-card">
              <header class="evidence-card__head">
                <div>
                  <h3 class="evidence-card__title">{html.escape(serial)}</h3>
                  <p class="evidence-card__sub">{html.escape(model)} · FW {html.escape(firmware)}{host_sub}</p>
                </div>
                <div class="evidence-card__badges">
                  {self._grade_badge(grade)}
                  {self._status_badge(str(status), score_for_badge)}
                  {cert_badge}
                </div>
              </header>
              <dl class="evidence-metrics">
                <div><dt>Score</dt><dd class="mono">{html.escape(str(score_display))}</dd></div>
                <div><dt>Protocol</dt><dd>{html.escape(str(device.get("transport_protocol") or "—"))}</dd></div>
                <div><dt>Capacity</dt><dd>{html.escape(self._format_capacity(device.get("bytes") or device.get("capacity")))}</dd></div>
                <div><dt>POH</dt><dd class="mono">{html.escape(str(device.get("power_on_hours") if device.get("power_on_hours") is not None else "—"))}</dd></div>
              </dl>
              <div class="evidence-rationale">
                <h4>Certification rationale</h4>
                <p>{html.escape(rationale)}</p>
              </div>
              {extra_html}
              <div class="evidence-deductions">
                <h4>Grading deductions</h4>
                {self._render_deduction_list(self._device_deductions(device), ungraded=ungraded)}
              </div>
            </article>"""

    @staticmethod
    def _nvme_health_log_dict(device: dict) -> dict:
        log = device.get("nvme_smart_health_information_log")
        return log if isinstance(log, dict) else {}

    @staticmethod
    def _nvme_log_field(device: dict, key: str) -> str | int | float:
        v = ReportGenerator._nvme_health_log_dict(device).get(key)
        if v is None:
            return "—"
        return v

    @staticmethod
    def _nvme_selftest_current_string(device: dict) -> str:
        log = device.get("nvme_self_test_log")
        if not isinstance(log, dict):
            return "—"
        op = log.get("current_self_test_operation")
        if isinstance(op, dict) and op.get("string"):
            return str(op["string"])
        return "—"

    @staticmethod
    def _format_nested_cell(val) -> str:
        """Format OCP / nested values for table cells."""
        if val is None:
            return "—"
        if isinstance(val, dict | list):
            try:
                return json.dumps(val, ensure_ascii=False, default=str)
            except TypeError:
                return str(val)
        text = str(val).strip()
        # #126: SCSI verify-log "not applicable" and empty cells use the report em dash
        if text.casefold() in {"", "-", "—", "n/a", "na", "none", "not applicable", "not reported"}:
            return "—"
        return text

    def _nvme_extended_column_specs(self) -> list[tuple[str, object]]:
        """Per-field columns from ``nvme_smart_health_information_log`` (+ self-test status)."""
        g = ReportGenerator._nvme_log_field
        return [
            ("NVMe data units read", lambda d: g(d, "data_units_read")),
            ("NVMe data units written", lambda d: g(d, "data_units_written")),
            ("NVMe host reads", lambda d: g(d, "host_reads")),
            ("NVMe host writes", lambda d: g(d, "host_writes")),
            ("Controller busy time (min)", lambda d: g(d, "controller_busy_time")),
            ("NVMe power cycles (log)", lambda d: g(d, "power_cycles")),
            ("NVMe POH (log)", lambda d: g(d, "power_on_hours")),
            ("Unsafe shutdowns", lambda d: g(d, "unsafe_shutdowns")),
            ("Error log entries", lambda d: g(d, "num_err_log_entries")),
            ("Warning temp time (min)", lambda d: g(d, "warning_temp_time")),
            ("Critical comp time (min)", lambda d: g(d, "critical_comp_time")),
            ("Self-test current", ReportGenerator._nvme_selftest_current_string),
        ]

    @staticmethod
    def _devices_any_proto(devices: list[dict], proto: str) -> bool:
        return any(d.get("transport_protocol") == proto for d in devices)

    @staticmethod
    def _ata_attr_ids_union(devices: list[dict]) -> list[int]:
        ids: set[int] = set()
        for d in devices:
            if d.get("transport_protocol") != "ATA":
                continue
            attrs = d.get("smart_attributes")
            if not isinstance(attrs, list):
                continue
            for a in attrs:
                if not isinstance(a, dict) or "id" not in a:
                    continue
                try:
                    ids.add(int(a["id"]))
                except (TypeError, ValueError):
                    pass
        return sorted(ids)

    @staticmethod
    def _ata_attr_label(devices: list[dict], attr_id: int) -> str:
        for d in devices:
            if d.get("transport_protocol") != "ATA":
                continue
            attrs = d.get("smart_attributes")
            if not isinstance(attrs, list):
                continue
            for a in attrs:
                if isinstance(a, dict) and a.get("id") == attr_id:
                    name = a.get("name")
                    if name:
                        return str(name)
        return ""

    @staticmethod
    def _ata_smart_attr_cell(device: dict, attr_id: int) -> str:
        if device.get("transport_protocol") != "ATA":
            return "—"
        attrs = device.get("smart_attributes")
        if not isinstance(attrs, list):
            return "—"
        for a in attrs:
            if not isinstance(a, dict) or a.get("id") != attr_id:
                continue
            parts: list[str] = []
            if "value" in a:
                parts.append(f"value={a['value']}")
            if "worst" in a:
                parts.append(f"worst={a['worst']}")
            if "thresh" in a:
                parts.append(f"thresh={a['thresh']}")
            raw = a.get("raw")
            if isinstance(raw, dict):
                rs = raw.get("string")
                if rs is not None:
                    parts.append(f"raw={rs}")
                elif raw.get("value") is not None:
                    parts.append(f"raw={raw['value']}")
            if "when_failed" in a and a.get("when_failed"):
                parts.append(f"when_failed={a['when_failed']}")
            return "; ".join(parts) if parts else "—"
        return "—"

    @staticmethod
    def _scsi_error_counter_paths_union(devices: list[dict]) -> list[str]:
        paths: set[str] = set()
        for d in devices:
            if d.get("transport_protocol") != "SCSI":
                continue
            sa = d.get("smart_attributes")
            if not isinstance(sa, dict):
                continue
            for section, sub in sa.items():
                if not isinstance(sub, dict):
                    continue
                for k in sub.keys():
                    paths.add(f"{section}.{k}")
        return sorted(paths)

    @staticmethod
    def _scsi_error_counter_cell(device: dict, path: str) -> str:
        if device.get("transport_protocol") != "SCSI":
            return "—"
        sa = device.get("smart_attributes")
        if not isinstance(sa, dict):
            return "—"
        section, _, key = path.partition(".")
        if not key:
            return "—"
        sub = sa.get(section)
        if not isinstance(sub, dict):
            return "—"
        return ReportGenerator._format_nested_cell(sub.get(key))

    @staticmethod
    def _nvme_nested_value(val) -> bool:
        return isinstance(val, dict | list)

    @staticmethod
    def _nvme_log_table_blob_key_casefolds() -> frozenset[str]:
        """Top-level NVMe log keys that hold row arrays (use row-count + JSON modal, not cells)."""
        return frozenset(s.casefold() for s in ("table", "entries", "results"))

    @staticmethod
    def _nvme_scalar_keys_union(devices: list[dict], log_attr: str) -> list[str]:
        """Keys in an NVMe log dict whose values are never list/dict across devices (safe table cells)."""
        keys: set[str] = set()
        nested: set[str] = set()
        blob_cf = ReportGenerator._nvme_log_table_blob_key_casefolds()
        for d in devices:
            log = d.get(log_attr)
            if not isinstance(log, dict):
                continue
            for k, v in log.items():
                if isinstance(k, str) and k.casefold() in blob_cf:
                    nested.add(k)
                    continue
                keys.add(k)
                if ReportGenerator._nvme_nested_value(v):
                    nested.add(k)
        return sorted(keys - nested)

    @staticmethod
    def _nvme_log_scalar_cell_value(v) -> str:
        """Single cell for NVMe log scalars; never inline large structures."""
        if v is None:
            return "—"
        if ReportGenerator._nvme_nested_value(v):
            return "—"
        if isinstance(v, str) and len(v) > 240:
            t = v.lstrip()
            if t.startswith(("[", "{")):
                return "—"
        return str(v)

    @staticmethod
    def _nvme_err_log_scalar_field(device: dict, key: str) -> str:
        log = device.get("nvme_error_information_log")
        if not isinstance(log, dict):
            return "—"
        v = log.get(key)
        return ReportGenerator._nvme_log_scalar_cell_value(v)

    @staticmethod
    def _nvme_selftest_scalar_field(device: dict, key: str) -> str:
        log = device.get("nvme_self_test_log")
        if not isinstance(log, dict):
            return "—"
        v = log.get(key)
        return ReportGenerator._nvme_log_scalar_cell_value(v)

    @staticmethod
    def _nvme_error_table_len(device: dict) -> int:
        log = device.get("nvme_error_information_log")
        if not isinstance(log, dict):
            return 0
        for k in ("table", "entries"):
            t = log.get(k)
            if isinstance(t, list):
                return len(t)
        return 0

    @staticmethod
    def _nvme_selftest_table_len(device: dict) -> int:
        log = device.get("nvme_self_test_log")
        if not isinstance(log, dict):
            return 0
        for k in ("table", "entries"):
            t = log.get(k)
            if isinstance(t, list):
                return len(t)
        return 0

    @staticmethod
    def _nvme_ocp_summary(device: dict) -> str:
        o = device.get("ocp_smart_log")
        if not isinstance(o, dict) or not o:
            return "—"
        return f"Yes ({len(o)} fields)"

    @staticmethod
    def _nvme_ocp_keys_union(devices: list[dict]) -> list[str]:
        """Stable union of OCP SMART log (C0h) field names across NVMe devices."""
        keys: set[str] = set()
        for d in devices:
            o = d.get("ocp_smart_log")
            if isinstance(o, dict) and o:
                keys.update(o.keys())
        return sorted(keys)

    @staticmethod
    def _format_ocp_smart_value(val) -> str:
        """Render one OCP field for table/CSV (handles 128-bit hi/lo from nvme-cli JSON)."""
        if val is None:
            return "—"
        if isinstance(val, dict):
            if "hi" in val and "lo" in val:
                try:
                    hi = int(val["hi"]) & 0xFFFFFFFFFFFFFFFF
                    lo = int(val["lo"]) & 0xFFFFFFFFFFFFFFFF
                    return str((hi << 64) | lo)
                except (TypeError, ValueError):
                    pass
            try:
                s = json.dumps(val, ensure_ascii=False, default=str)
            except TypeError:
                s = str(val)
            return s if len(s) <= 200 else s[:197] + "…"
        if isinstance(val, list):
            try:
                s = json.dumps(val, ensure_ascii=False, default=str)
            except TypeError:
                s = str(val)
            return s if len(s) <= 200 else s[:197] + "…"
        return str(val)

    @staticmethod
    def _ocp_smart_field_cell(device: dict, key: str) -> str:
        o = device.get("ocp_smart_log")
        if not isinstance(o, dict):
            return "—"
        return ReportGenerator._format_ocp_smart_value(o.get(key))

    @staticmethod
    def _nvme_row_json_base_id(device: dict, row_index: int) -> str:
        serial = ReportGenerator._serial_label(device)
        safe = "".join(c if c.isalnum() else "_" for c in serial)[:64]
        if not safe.strip("_"):
            safe = "unknown"
        return f"jlog_{row_index}_{safe}"

    @staticmethod
    def _json_script_tag(element_id: str, obj) -> str:
        payload = json.dumps(obj, ensure_ascii=False, default=str)
        payload = payload.replace("<", "\\u003c")
        return f'<script type="application/json" id="{html.escape(element_id)}">{payload}</script>'

    def _nvme_panel_json_scripts(self, devices: list[dict]) -> str:
        parts: list[str] = []
        for idx, d in enumerate(devices):
            if d.get("transport_protocol") != "NVMe":
                continue
            bid = self._nvme_row_json_base_id(d, idx)
            err = d.get("nvme_error_information_log")
            if isinstance(err, dict) and err:
                parts.append(self._json_script_tag(f"{bid}-err", err))
            st = d.get("nvme_self_test_log")
            if isinstance(st, dict) and st:
                parts.append(self._json_script_tag(f"{bid}-st", st))
            ocp = d.get("ocp_smart_log")
            if isinstance(ocp, dict) and ocp:
                parts.append(self._json_script_tag(f"{bid}-ocp", ocp))
        if not parts:
            return ""
        inner = "\n".join(parts)
        return f'<div class="nvme-json-blobs" aria-hidden="true">\n{inner}\n</div>'

    def _panel_includes_nvme_logs(self, title: str, devices: list[dict]) -> bool:
        if title == "NVMe SSD":
            return True
        return title == "Other" and self._devices_any_proto(devices, "NVMe")

    def _nvme_log_buttons_html(self, device: dict, row_index: int) -> str:
        if device.get("transport_protocol") != "NVMe":
            return '<td class="cell-stat cell-nvme-log-btns">—</td>'
        bid = self._nvme_row_json_base_id(device, row_index)
        btns: list[str] = []
        if isinstance(device.get("nvme_error_information_log"), dict) and device["nvme_error_information_log"]:
            eid = html.escape(f"{bid}-err")
            btns.append(
                f'<button type="button" class="btn-json-log" data-json-id="{eid}" '
                f'data-title="NVMe error information log">Error log</button>'
            )
        if isinstance(device.get("nvme_self_test_log"), dict) and device["nvme_self_test_log"]:
            eid = html.escape(f"{bid}-st")
            btns.append(
                f'<button type="button" class="btn-json-log" data-json-id="{eid}" '
                f'data-title="NVMe self-test log">Self-test log</button>'
            )
        if isinstance(device.get("ocp_smart_log"), dict) and device["ocp_smart_log"]:
            eid = html.escape(f"{bid}-ocp")
            btns.append(
                f'<button type="button" class="btn-json-log" data-json-id="{eid}" '
                f'data-title="OCP SMART extended log (C0h)">OCP C0h</button>'
            )
        inner = '<div class="nvme-log-btns">' + "".join(btns) + "</div>" if btns else "—"
        return f'<td class="cell-stat cell-nvme-log-btns">{inner}</td>'

    @staticmethod
    def _nvme_csv_json_column_names(cat: str, cat_devices: list[dict]) -> list[str]:
        if cat == "NVMe SSD":
            return [
                "NVMe error log (full JSON)",
                "NVMe self-test log (full JSON)",
                "OCP SMART C0h (full JSON)",
            ]
        if cat == "Other" and ReportGenerator._devices_any_proto(cat_devices, "NVMe"):
            return [
                "NVMe error log (full JSON)",
                "NVMe self-test log (full JSON)",
                "OCP SMART C0h (full JSON)",
            ]
        return []

    @staticmethod
    def _nvme_csv_json_column_fns(cat: str, cat_devices: list[dict]) -> list[tuple[str, object]]:
        names = ReportGenerator._nvme_csv_json_column_names(cat, cat_devices)
        if not names:
            return []
        return [
            (names[0], ReportGenerator._csv_json_nvme_error_log),
            (names[1], ReportGenerator._csv_json_nvme_selftest_log),
            (names[2], ReportGenerator._csv_json_ocp_log),
        ]

    @staticmethod
    def _csv_json_nvme_error_log(device: dict) -> str:
        if device.get("transport_protocol") != "NVMe":
            return ""
        log = device.get("nvme_error_information_log")
        if not isinstance(log, dict) or not log:
            return ""
        return json.dumps(log, ensure_ascii=False, default=str)

    @staticmethod
    def _csv_json_nvme_selftest_log(device: dict) -> str:
        if device.get("transport_protocol") != "NVMe":
            return ""
        log = device.get("nvme_self_test_log")
        if not isinstance(log, dict) or not log:
            return ""
        return json.dumps(log, ensure_ascii=False, default=str)

    @staticmethod
    def _csv_json_ocp_log(device: dict) -> str:
        if device.get("transport_protocol") != "NVMe":
            return ""
        log = device.get("ocp_smart_log")
        if not isinstance(log, dict) or not log:
            return ""
        return json.dumps(log, ensure_ascii=False, default=str)

    def _base_column_specs(self) -> list[tuple[str, object]]:
        """Columns common to every device type (identity, capacity, cross-protocol health)."""
        cap = self._format_capacity

        def serial(d: dict) -> str:
            return self._serial_label(d)

        def pending(d: dict):
            v = d.get("pending_sectors")
            if v is not None:
                return v
            return d.get("pending_reallocated_sectors", "—")

        host_specs: list[tuple[str, object]] = []
        if self.show_host_columns:
            host_specs = [
                ("Host", lambda d: d.get("machine_name") or "—"),
                ("Scanned at", lambda d: format_scan_time(d.get("host_scanned_at"))),
            ]

        return [
            ("Serial", serial),
            *host_specs,
            ("Model", lambda d: d.get("model_number", "—")),
            ("Vendor", lambda d: d.get("vendor", "—")),
            ("Protocol", lambda d: d.get("transport_protocol", "—")),
            ("Interface", lambda d: d.get("interface_link", "—")),
            ("Media", lambda d: d.get("media_type", "—")),
            ("Capacity", lambda d: cap(d.get("capacity") or d.get("bytes"))),
            ("Firmware", lambda d: d.get("firmware_revision", "—")),
            ("Form factor", lambda d: d.get("form_factor", "—")),
            ("Rotation rate", lambda d: d.get("rotation_rate", "—")),
            ("SMART status", lambda d: d.get("smart_status", "—")),
            ("Power-on hours", lambda d: d.get("power_on_hours", "—")),
            ("Power cycles", lambda d: d.get("power_cycle_count", "—")),
            ("Load cycles", lambda d: d.get("load_cycle_count", "—")),
            ("Start/stop count", lambda d: d.get("start_stop_count", "—")),
            ("Temperature °C", lambda d: d.get("current_temperature", "—")),
            ("Highest temp °C", lambda d: d.get("highest_temperature", "—")),
            ("Max rated temp °C", lambda d: d.get("maximum_temperature", "—")),
            ("Reallocated sectors", lambda d: d.get("reallocated_sectors", "—")),
            ("Pending sectors", pending),
            ("Uncorrectable errors", lambda d: d.get("uncorrectable_errors", "—")),
            ("Offline uncorrectable", lambda d: d.get("offline_uncorrectable_sectors", "—")),
            ("Non-medium errors", lambda d: d.get("non_medium_errors", "—")),
        ]

    @staticmethod
    def _nvme_summary_column_specs() -> list[tuple[str, object]]:
        """NVMe health / endurance fields not covered by the extended health log."""
        return [
            ("NVMe % used", lambda d: d.get("percentage_used", "—")),
            ("Avail spare %", lambda d: d.get("available_spare", "—")),
            ("Critical warning", lambda d: d.get("critical_warning", "—")),
            ("Media errors", lambda d: d.get("media_errors", "—")),
            ("Data written (TB)", lambda d: d.get("data_written_tb", "—")),
            ("NVMe self-test fails", lambda d: d.get("nvme_self_test_failed_count", "—")),
        ]

    @staticmethod
    def _ata_ssd_endurance_column_specs() -> list[tuple[str, object]]:
        return [
            ("SSD % used (ATA)", lambda d: d.get("ssd_percentage_used_endurance", "—")),
        ]

    @staticmethod
    def _devices_any_ata_ssd(devices: list[dict]) -> bool:
        return any(d.get("transport_protocol") == "ATA" and d.get("media_type") == "SSD" for d in devices)

    @staticmethod
    def _hardware_columns() -> list[tuple]:
        def advisories(device: dict) -> str:
            return " | ".join(
                f"{item.get('severity')} {item.get('url')}"
                for item in device.get("firmware_advisories") or []
                if isinstance(item, dict)
            )

        return [
            ("Drive class evidence", lambda d: d.get("drive_class_reason")),
            ("Passthrough", lambda d: d.get("transport")),
            ("Recording type", lambda d: d.get("recording_type")),
            ("SED locking enabled", lambda d: d.get("sed_locking_enabled")),
            ("SED locked", lambda d: d.get("sed_locked")),
            ("Sanitize status", lambda d: d.get("sanitize_status")),
            ("Global data erased (controller)", lambda d: d.get("erase_verified")),
            ("Firmware advisories", advisories),
        ]

    def _grading_tail_specs(self) -> list[tuple[str, object]]:
        def _join_list(key: str):
            def _fn(d: dict):
                values = d.get(key) or []
                if not values:
                    return "—"
                return " | ".join(str(v) for v in values)

            return _fn

        return [
            ("Health score", lambda d: d.get("health_score", "—")),
            ("Grade", lambda d: d.get("final_grade") or d.get("health_grade", "—")),
            ("Health status", lambda d: d.get("health_status", "—")),
            ("Grading status", lambda d: d.get("grading_status", "—")),
            ("Ungraded reasons", _join_list("ungraded_reasons")),
            ("Warning flags", _join_list("warning_flags")),
            ("Fail reason codes", _join_list("fail_reason_codes")),
            ("Age-cap grade", lambda d: d.get("age_cap_grade", "—")),
            ("Defect grade", lambda d: d.get("defect_grade", "—")),
            ("Multi-factor applied", lambda d: d.get("multi_factor_applied", "—")),
            ("Revert eligible", lambda d: d.get("revert_eligible", "—")),
            ("Revert certified", lambda d: d.get("revert_certified", "—")),
            ("Recommended use", lambda d: d.get("recommended_use", "—")),
            ("Drive class", lambda d: d.get("drive_class", "—")),
            *self._hardware_columns(),
            ("Scan timestamp", lambda d: d.get("scan_timestamp", "—")),
            ("Revert standard version", lambda d: d.get("revert_standard_version", "—")),
            ("CDI certified", lambda d: "Yes" if d.get("is_certified") else "No"),
            ("Certification rationale", lambda d: d.get("certification_rationale", "—")),
            ("Deductions", lambda d: self._format_deductions_short(self._device_deductions(d))),
        ]

    def _nvme_supplemental_column_specs(self, devices: list[dict]) -> list[tuple]:
        """NVMe-only: compact scalar log fields, row counts, OCP summary, and HTML log viewers."""
        out: list[tuple] = [
            ("NVMe error log rows", lambda d: ReportGenerator._nvme_error_table_len(d)),
            ("NVMe self-test rows", lambda d: ReportGenerator._nvme_selftest_table_len(d)),
            ("OCP C0h summary", lambda d: ReportGenerator._nvme_ocp_summary(d)),
        ]
        for k in ReportGenerator._nvme_scalar_keys_union(devices, "nvme_error_information_log"):
            label = f"NVMe error log — {k}"
            out.append((label, lambda d, kk=k: ReportGenerator._nvme_err_log_scalar_field(d, kk)))
        for k in ReportGenerator._nvme_scalar_keys_union(devices, "nvme_self_test_log"):
            label = f"NVMe self-test log — {k}"
            out.append((label, lambda d, kk=k: ReportGenerator._nvme_selftest_scalar_field(d, kk)))
        for k in ReportGenerator._nvme_ocp_keys_union(devices):
            label = f"OCP SMART — {k}"
            out.append((label, lambda d, kk=k: ReportGenerator._ocp_smart_field_cell(d, kk)))
        out.append((_NVME_HTML_LOGS_HEADER, lambda d: "", "html"))
        return out

    def _ata_smart_column_specs(self, devices: list[dict]) -> list[tuple[str, object]]:
        if not self._devices_any_proto(devices, "ATA"):
            return []
        out: list[tuple[str, object]] = []
        for aid in self._ata_attr_ids_union(devices):
            name = self._ata_attr_label(devices, aid)
            title = f"SMART attr {aid}" + (f" ({name})" if name else "")
            out.append((title, lambda d, i=aid: ReportGenerator._ata_smart_attr_cell(d, i)))
        return out

    def _scsi_smart_column_specs(self, devices: list[dict]) -> list[tuple[str, object]]:
        if not self._devices_any_proto(devices, "SCSI"):
            return []
        out: list[tuple[str, object]] = []
        for path in self._scsi_error_counter_paths_union(devices):
            label = f"SCSI error log — {path.replace('.', ' › ')}"
            out.append((label, lambda d, p=path: ReportGenerator._scsi_error_counter_cell(d, p)))
        return out

    def _advanced_column_specs(self, category: str, devices: list[dict]):
        """Wide table: base columns plus only fields relevant to this sidebar category / protocol.

        CSV still unions headers across categories via ``_advanced_csv_headers``; each HTML tab
        shows a narrow, protocol-appropriate set of columns.
        """
        base = self._base_column_specs()
        tail = self._grading_tail_specs()

        if category == "NVMe SSD":
            return (
                base
                + self._nvme_summary_column_specs()
                + self._nvme_extended_column_specs()
                + self._nvme_supplemental_column_specs(devices)
                + tail
            )

        if category in ("SATA HDD", "SATA SSD"):
            ata_extra: list[tuple[str, object]] = []
            if category == "SATA SSD":
                ata_extra.extend(self._ata_ssd_endurance_column_specs())
            return base + ata_extra + self._ata_smart_column_specs(devices) + tail

        if category in ("SAS HDD", "SAS SSD"):
            return base + self._scsi_smart_column_specs(devices) + tail

        # Other: include only blocks for protocols actually present
        if category == "Other":
            mid: list[tuple[str, object]] = []
            if self._devices_any_proto(devices, "NVMe"):
                mid.extend(self._nvme_summary_column_specs())
                mid.extend(self._nvme_extended_column_specs())
                mid.extend(self._nvme_supplemental_column_specs(devices))
            if self._devices_any_ata_ssd(devices):
                mid.extend(self._ata_ssd_endurance_column_specs())
            mid.extend(self._ata_smart_column_specs(devices))
            mid.extend(self._scsi_smart_column_specs(devices))
            return base + mid + tail

        return base + tail

    @staticmethod
    def _advanced_csv_headers(columns: dict, json_columns: dict) -> list[str]:
        """Generate headers from the same per-category specs used for each row."""
        order = [label for label, _ in _REPORT_TABS] + ["Other"]
        headers = {"Report category": None}
        for cat in [c for c in order if c in columns] + [c for c in columns if c not in order]:
            for spec in (*columns[cat], *json_columns[cat]):
                headers[spec[0]] = None
        return list(headers)

    def _category_panel(self, title: str, slug: str, devices: list[dict]) -> str:
        panel_class = "" if devices else " tab-panel--empty"
        if not devices:
            # On paper an empty category is a wasted page.
            body = '<p class="empty-cat">No devices in this category.</p>'
        else:
            rows_simple = "".join(self._generate_row_simple(d) for d in devices)
            evidence = "".join(self._evidence_card_html(d) for d in devices)
            specs = self._advanced_column_specs(title, devices)
            thead_adv = "".join(
                self._advanced_header_cell_html(ReportGenerator._spec_triple(s)[0], idx == 0)
                for idx, s in enumerate(specs)
            )
            rows_adv = "".join(self._generate_row_advanced(d, specs, row_index=i) for i, d in enumerate(devices))
            nvme_scripts = ""
            if self._panel_includes_nvme_logs(title, devices):
                nvme_scripts = self._nvme_panel_json_scripts(devices)
            body = (
                self._simple_table_html(rows_simple, show_hosts=self.show_host_columns)
                + f'<div class="evidence-grid simple-only">{evidence}</div>'
                + self._advanced_table_html(thead_adv, rows_adv, nvme_scripts)
            )

        return f"""
        <section class="tab-panel{panel_class}" data-panel="{html.escape(slug)}" aria-labelledby="hdr-{html.escape(slug)}">
            <h2 class="cat-head" id="hdr-{html.escape(slug)}">{html.escape(title)}</h2>

            {body}
        </section>"""

    def _generate_row_simple(self, device: dict) -> str:
        """Grading-focused row (serial + score + grade badge)."""
        score = device.get("health_score")
        grade = _report_grade(device)
        status = device.get("health_status", "Unknown")
        model = str(device.get("model_number") or "—")
        score_display = "—" if score is None else score
        score_for_badge = score if isinstance(score, int) else None
        host_cells = ""
        if self.show_host_columns:
            host_name = str(device.get("machine_name") or "—")
            scanned_at = format_scan_time(device.get("host_scanned_at"))
            host_cells = (
                f'<td class="host">{html.escape(host_name)}</td><td class="mono">{html.escape(scanned_at)}</td>'
            )
        return (
            f'<tr data-grade="{grade}">'
            f'<td class="col-serial">{html.escape(self._serial_label(device))}</td>'
            f"{host_cells}"
            f'<td class="model">{html.escape(model)}</td>'
            f'<td class="mono">{html.escape(self._format_capacity(device.get("bytes") or device.get("capacity")))}</td>'
            f'<td class="score mono">{html.escape(str(score_display))}</td>'
            f"<td>{self._grade_badge(grade)}</td>"
            f"<td>{self._status_badge(str(status), score_for_badge)}</td>"
            '<td class="interactive"><button class="evidence" aria-haspopup="dialog">Evidence '
            f"{_icon('m9 6 6 6-6 6')}</button></td>"
            "</tr>"
        )

    def _generate_row_advanced(self, device: dict, specs: list, row_index: int = 0) -> str:
        """One row: all SMART / statistics columns."""
        cells = []
        for idx, spec in enumerate(specs):
            header, fn, mode = self._spec_triple(spec)
            if mode == "html":
                if header == _NVME_HTML_LOGS_HEADER:
                    cells.append(self._nvme_log_buttons_html(device, row_index))
                else:
                    cells.append('<td class="cell-stat">—</td>')
                continue
            try:
                raw = fn(device)
            except Exception:
                raw = "—"
            cells.append(self._advanced_cell_html(header, raw, first_col=(idx == 0)))
        return f"<tr>{''.join(cells)}</tr>"

    @staticmethod
    def _display_column_label(header: str) -> str:
        if header == _NVME_HTML_LOGS_HEADER:
            return "Logs (JSON)"
        if header == "NVMe error log rows":
            return "Err rows"
        if header == "NVMe self-test rows":
            return "ST rows"
        if header == "OCP C0h summary":
            return "OCP C0h"
        if header.startswith("SMART attr "):
            compact = header.replace("SMART attr ", "Attr ", 1)
            return compact.replace("_", " ")
        if header.startswith("SCSI error log — "):
            return header.replace("SCSI error log — ", "SCSI ", 1).replace(" › ", " / ")
        if header.startswith("NVMe error log — "):
            return header.replace("NVMe error log — ", "NVMe err ", 1)
        if header.startswith("NVMe self-test log — "):
            return header.replace("NVMe self-test log — ", "Self-test ", 1)
        if header.startswith("OCP SMART — "):
            return "OCP " + header[len("OCP SMART — ") :]
        replacements = {
            "Controller busy time (min)": "Busy min",
            "Warning temp time (min)": "Warn temp min",
            "Critical comp time (min)": "Critical temp min",
            "NVMe data units read": "Data units read",
            "NVMe data units written": "Data units written",
            "NVMe host reads": "Host reads",
            "NVMe host writes": "Host writes",
            "NVMe power cycles (log)": "NVMe power cycles",
            "NVMe POH (log)": "NVMe POH",
            "NVMe self-test fails": "Self-test fails",
            "NVMe % used": "Percent used",
            "SSD % used (ATA)": "Percent used",
            "Temperature °C": "Temp °C",
            "Highest temp °C": "Peak temp °C",
            "Max rated temp °C": "Max rated °C",
        }
        return replacements.get(header, header)

    def _advanced_header_cell_html(self, header: str, first_col: bool = False) -> str:
        title = html.escape(header)
        display = html.escape(self._display_column_label(header))
        classes = "col-head"
        if first_col:
            classes += " col-head--key"
        return f'<th class="{classes}" scope="col" title="{title}">{display}</th>'

    @staticmethod
    def _format_scalar_for_display(raw) -> str:
        """Coerce smartctl-style objects to readable table text."""
        if isinstance(raw, dict):
            for key in ("string", "name"):
                val = raw.get(key)
                if val not in (None, ""):
                    return str(val).strip()
            if set(raw.keys()) == {"value"}:
                return str(raw["value"]).strip()
            try:
                s = json.dumps(raw, ensure_ascii=False, default=str)
            except TypeError:
                s = str(raw)
            return s if len(s) <= 200 else s[:197] + "…"
        if isinstance(raw, list):
            try:
                s = json.dumps(raw, ensure_ascii=False, default=str)
            except TypeError:
                s = str(raw)
            return s if len(s) <= 200 else s[:197] + "…"
        return str(raw).strip()

    @staticmethod
    def _normalize_display_value(raw) -> tuple[str, str]:
        if raw is None:
            return "—", "is-missing"
        if isinstance(raw, bool):
            return ("Yes" if raw else "No"), "is-bool"

        text = ReportGenerator._format_scalar_for_display(raw)
        if text.casefold() in {
            "",
            "-",
            "—",
            "none",
            "n/a",
            "na",
            "not reported",
            "not applicable",
        }:
            return "—", "is-missing"
        return text, ""

    def _format_advanced_cell_text(self, header: str, raw) -> tuple[str, str]:
        text, variant = self._normalize_display_value(raw)
        if variant == "is-missing":
            return text, variant
        if header.startswith("SMART attr ") and "; " in text:
            return text.replace("; ", "\n"), "is-multiline"
        return text, variant

    def _advanced_cell_html(self, header: str, raw, first_col: bool = False) -> str:
        text, variant = self._format_advanced_cell_text(header, raw)
        classes = ["cell-stat"]
        if first_col:
            classes.append("col-serial")
        if variant:
            classes.append(f"cell-stat--{variant}")
        class_attr = " ".join(classes)
        if variant == "is-multiline":
            inner = f'<span class="cell-stat__body">{html.escape(text)}</span>'
        else:
            inner = f'<span class="cell-stat__clamp">{html.escape(text)}</span>'
        return f'<td class="{class_attr}">{inner}</td>'

    @staticmethod
    def _simple_table_html(rows_simple: str, show_hosts: bool = False) -> str:
        host_headers = "<th>Host</th><th>Scanned at</th>" if show_hosts else ""
        return f"""
            <div class="table-wrap simple-only">
                <table class="device-table device-table--simple">
                    <thead>
                        <tr>
                            <th>Serial</th>{host_headers}
                            <th>Model</th><th>Capacity</th>
                            <th>Score</th>
                            <th>Final grade</th>
                            <th>Status</th><th class="interactive" aria-label="Evidence"></th>
                        </tr>
                    </thead>
                    <tbody>{rows_simple}</tbody>
                </table>
            </div>"""

    @staticmethod
    def _advanced_table_html(thead_adv: str, rows_adv: str, after_table: str = "") -> str:
        return f"""
            <div class="table-wrap advanced-only">
                <table class="device-table device-table--wide">
                    <thead><tr>{thead_adv}</tr></thead>
                    <tbody>{rows_adv}</tbody>
                </table>
                {after_table}
            </div>"""

    def _format_capacity(self, capacity) -> str:
        """Format capacity in human-readable form."""
        if capacity is None:
            return "-"

        try:
            bytes_val = int(capacity)
        except (ValueError, TypeError):
            return str(capacity)

        units = ["B", "KB", "MB", "GB", "TB", "PB"]
        unit_idx = 0
        value = float(bytes_val)

        while value >= 1000 and unit_idx < len(units) - 1:
            value /= 1000
            unit_idx += 1

        if value >= 100:
            return f"{value:.0f} {units[unit_idx]}"
        if value >= 10:
            return f"{value:.1f} {units[unit_idx]}"
        return f"{value:.2f} {units[unit_idx]}"

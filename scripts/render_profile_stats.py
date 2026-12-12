#!/usr/bin/env python3
"""Render self-contained SVG cards from a profile statistics snapshot."""

import argparse
from contextlib import ExitStack
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape


ROOT = Path(__file__).resolve().parents[1]
SVG = "{http://www.w3.org/2000/svg}"
WIDTH = 500
HEIGHT = 300
BAR_WIDTH = WIDTH - 56
MAX_LANGUAGE_ROWS = 5
CARD_NAMES = ("github-stats.svg", "languages.svg")
TRAFFIC_CARD = "repository-traffic.svg"
TRAFFIC_SIZE = (1000, 400)
TRAFFIC_METRICS = (
    ("views", "Views", "#8CE9F9"),
    ("summed_repository_unique_visitors", "Unique visitors", "#BBD5E5"),
    ("clones", "Clones", "#8CDEB1"),
    ("summed_repository_unique_cloners", "Unique cloners", "#BBD5E5"),
)

# GitHub Primer Octicons mark-github-24, also used in assets/github-badge.svg.
GITHUB_ICON = (
    "M10.226 17.284c-2.965-.36-5.054-2.493-5.054-5.256 0-1.123.404-2.336 "
    "1.078-3.144-.292-.741-.247-2.314.09-2.965.898-.112 2.111.36 2.83 1.01."
    "853-.269 1.752-.404 2.853-.404 1.1 0 1.999.135 2.807.382.696-.629 "
    "1.932-1.1 2.83-.988.315.606.36 2.179.067 2.942.72.854 1.101 2 1.101 "
    "3.167 0 2.763-2.089 4.852-5.098 5.234.763.494 1.28 1.572 1.28 "
    "2.807v2.336c0 .674.561 1.056 1.235.786 4.066-1.55 7.255-5.615 "
    "7.255-10.646C23.5 6.188 18.334 1 11.978 1 5.62 1 .5 6.188.5 "
    "12.545c0 4.986 3.167 9.12 7.435 10.669.606.225 1.19-.18 "
    "1.19-.786V20.63a2.9 2.9 0 0 1-1.078.224c-1.483 0-2.359-.808-2.987-2.313-"
    ".247-.607-.517-.966-1.034-1.033-.27-.023-.359-.135-.359-.27 0-.27.45-.471."
    "898-.471.652 0 1.213.404 1.797 1.235.45.651.921.943 1.483.943.561 0 "
    ".92-.202 1.437-.719.382-.381.674-.718.944-.943"
)

# Familiar Linguist hues with lighter shades where needed on the navy card.
LANGUAGE_COLORS = {
    "C": "#A1A7B3",
    "C#": "#55B94E",
    "C++": "#F34B7D",
    "Go": "#00ADD8",
    "Java": "#B07219",
    "JavaScript": "#F1E05A",
    "Kotlin": "#A97BFF",
    "Lua": "#8278E4",
    "PHP": "#8993BE",
    "PowerShell": "#6188E7",
    "Python": "#3572A5",
    "Ruby": "#CC342D",
    "Rust": "#DEA584",
    "Shell": "#89E051",
    "Swift": "#F05138",
    "TypeScript": "#3178C6",
}
FALLBACK_COLORS = ("#62D9E7", "#B6A1F2", "#EB9CBC", "#72CCAA", "#E0BC66")


def count(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer.")
    return value


def utc_date(value, field):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value
    ):
        raise ValueError(f"{field} must be a UTC timestamp.")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read_snapshot(path):
    with path.open(encoding="utf-8") as file:
        snapshot = json.load(file)
    if (
        not isinstance(snapshot, dict)
        or type(snapshot.get("schema_version")) is not int
        or snapshot["schema_version"] != 1
        or snapshot.get("github_login") != "m-mehdi-sec"
    ):
        raise ValueError("Expected a version 1 snapshot for m-mehdi-sec.")

    collected = utc_date(snapshot.get("collected_at"), "collected_at")
    contribution_data = snapshot.get("contributions")
    if not isinstance(contribution_data, dict):
        raise ValueError("Missing contribution data.")
    count(contribution_data.get("total"), "Contribution total")
    start = utc_date(contribution_data.get("from"), "Contribution window start")
    end = utc_date(contribution_data.get("to"), "Contribution window end")
    midnight = datetime.combine(collected.date(), time.min, tzinfo=timezone.utc)
    if start != midnight - timedelta(days=364) or end != collected:
        raise ValueError("The contribution window must cover 365 UTC calendar days, including today.")

    repositories = count(snapshot.get("public_repository_count"), "Public repositories")
    projects = count(snapshot.get("public_code_project_count"), "Public code projects")
    languages = snapshot.get("language_bytes")
    if not isinstance(languages, dict):
        raise ValueError("Missing language byte counts.")
    for language, size in languages.items():
        if not language or language != language.strip() or not language.isprintable():
            raise ValueError("Invalid language name.")
        count(size, "Language bytes")
    total = count(snapshot.get("language_total_bytes"), "Total language bytes")
    if projects > repositories or total != sum(languages.values()) or bool(projects) != bool(total):
        raise ValueError("Snapshot counts are inconsistent.")
    return snapshot


def texture_defs(width, height, radius, accent="#61BEE0"):
    """Keep the hero's grid self-contained in each SVG."""
    return f"""    <pattern id="profile-grid" width="24" height="24" patternUnits="userSpaceOnUse">
      <path d="M24 0H0V24" fill="none" stroke="{accent}" stroke-opacity=".095"/>
      <circle cx="0" cy="0" r="1.25" fill="{accent}" fill-opacity=".15"/>
    </pattern>
    <clipPath id="profile-texture-clip">
      <rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="{radius}"/>
    </clipPath>"""


def texture_layer(width, height, accent="#61BEE0", *, opacity=".66"):
    return f"""  <g clip-path="url(#profile-texture-clip)" aria-hidden="true" opacity="{opacity}">
    <rect width="{width}" height="{height}" fill="url(#profile-grid)"/>
    <g fill="none" stroke="{accent}" stroke-opacity=".29" stroke-linecap="round">
      <path d="M-1 {height - 22}h20l10-10h18"/>
      <path d="M-1 {height - 12}h42l9-9h19"/>
      <path d="M{width + 1} 12h-38l-8 8h-26"/>
      <path d="M{width + 1} 22h-16l-12 12h-23"/>
    </g>
    <g fill="{accent}" fill-opacity=".53">
      <circle cx="47" cy="{height - 32}" r="1.6"/>
      <circle cx="69" cy="{height - 21}" r="1.6"/>
      <circle cx="{width - 71}" cy="20" r="1.6"/>
      <circle cx="{width - 50}" cy="34" r="1.6"/>
    </g>
  </g>"""


def card(title, description, prefix, icon, body, extra_defs="", *, size=(WIDTH, HEIGHT)):
    width, height = size
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"
     viewBox="0 0 {width} {height}" role="img" aria-labelledby="{prefix}-title {prefix}-description">
  <title id="{prefix}-title">{escape(title)}</title>
  <desc id="{prefix}-description">{escape(description)}</desc>
  <style>
    text {{ font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; }}
    .still {{ display: none; }}
    @media (prefers-reduced-motion: reduce) {{
      .motion {{ display: none; }}
      .still {{ display: inline; }}
    }}
  </style>
  <defs>
    <linearGradient id="{prefix}-background" x2="1" y2="1">
      <stop stop-color="#122D42"/>
      <stop offset=".46" stop-color="#0B1C2C"/>
      <stop offset="1" stop-color="#080F1D"/>
    </linearGradient>
    <linearGradient id="{prefix}-edge" x2="1" y2="1">
      <stop stop-color="#6198B1"/>
      <stop offset=".5" stop-color="#28485B"/>
      <stop offset="1" stop-color="#365E72"/>
    </linearGradient>
    <radialGradient id="{prefix}-halo" cx=".23" cy=".4" r=".7">
      <stop stop-color="#43BBD7" stop-opacity=".16"/>
      <stop offset="1" stop-color="#43BBD7" stop-opacity="0"/>
    </radialGradient>
{texture_defs(width, height, 18)}
{extra_defs}
  </defs>
  <rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="18" fill="url(#{prefix}-background)"/>
  <rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="18" fill="url(#{prefix}-halo)"/>
{texture_layer(width, height)}
  <rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="18"
        fill="none" stroke="url(#{prefix}-edge)" stroke-width="1.5"/>
  <path d="M25 3h{width - 50}" fill="none" stroke="#D3F8FF" stroke-opacity=".14" stroke-linecap="round"/>
  <rect x="26" y="22" width="36" height="36" rx="9" fill="#091625" stroke="#416A81"/>
{icon}
  <text x="74" y="47" fill="#F5F9FF" font-size="21" font-weight="700">{escape(title)}</text>
  <path d="M28 71h{width - 56}" fill="none" stroke="#81CFE6" stroke-opacity=".24"/>
  <path d="M28 71h33" fill="none" stroke="#73E3F8" stroke-opacity=".86" stroke-width="2" stroke-linecap="round"/>
{body}
</svg>
"""


def github_card(snapshot):
    title = "GitHub Activity"
    icon = f'  <path transform="translate(32 28)" fill="#FFFFFF" d="{GITHUB_ICON}"/>'
    if snapshot is None:
        contribution, repositories, projects = ("Unavailable",) * 3
        description = "GitHub statistics unavailable. Waiting for a verified statistics snapshot."
    else:
        contribution = f'{snapshot["contributions"]["total"]:,}'
        repositories = f'{snapshot["public_repository_count"]:,}'
        projects = f'{snapshot["public_code_project_count"]:,}'
        description = (
            f"{contribution} public contributions in the last year. {repositories} public repositories. "
            f"{projects} public code projects."
        )

    orbit_defs = """    <linearGradient id="github-ring" x2="1" y2="1">
      <stop stop-color="#8AF2FA"/>
      <stop offset=".48" stop-color="#4BBDDA" stop-opacity=".66"/>
      <stop offset="1" stop-color="#2C6D88" stop-opacity=".52"/>
    </linearGradient>
    <radialGradient id="github-ring-light">
      <stop stop-color="#3C9BB9" stop-opacity=".15"/>
      <stop offset="1" stop-color="#3C9BB9" stop-opacity="0"/>
    </radialGradient>"""
    ring_size = 16 if snapshot is None else min(46, 218 // len(contribution))
    right_size = 18 if snapshot is None else min(27, 269 // max(len(repositories), len(projects)))
    body = f"""  <circle cx="132" cy="158" r="77" fill="url(#github-ring-light)"/>
  <circle cx="132" cy="158" r="75" fill="none" stroke="#6BCAE1"
          stroke-opacity=".29" stroke-dasharray="1 5" stroke-linecap="round"/>
  <circle cx="132" cy="158" r="67" fill="#091623" fill-opacity=".72"
          stroke="url(#github-ring)" stroke-width="2"/>
  <g class="motion" transform="rotate(-42 132 158)">
    <animateTransform attributeName="transform" type="rotate" from="-42 132 158" to="318 132 158"
                      dur="22s" repeatCount="indefinite"/>
    <path d="M101 98.6
             Q115 88.5 132 88.8
             L132 93.2
             Q115 91 101 98.6 Z"
          fill="#72E4FC" fill-opacity=".85"/>
    <circle cx="132" cy="91" r="6" fill="#61E7FA" fill-opacity=".18"/>
    <circle cx="132" cy="91" r="2.6" fill="#D1FCFF"/>
  </g>
  <text x="132" y="157" fill="#F5F9FF" text-anchor="middle" font-size="{ring_size}"
        font-weight="750">{contribution}</text>
  <text x="132" y="179" fill="#B7D9E9" text-anchor="middle" font-size="11"
        font-weight="650" letter-spacing="1.3">CONTRIBUTIONS</text>

  <rect x="238" y="92" width="234" height="59" rx="10" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="254" y="112" fill="#BBD5E5" font-size="13" font-weight="600">Public repositories</text>
  <text x="254" y="139" fill="#F5F9FF" font-size="{right_size}" font-weight="750">{repositories}</text>
  <rect x="238" y="163" width="234" height="59" rx="10" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="254" y="183" fill="#BBD5E5" font-size="13" font-weight="600">Public code projects</text>
  <text x="254" y="210" fill="#F5F9FF" font-size="{right_size}" font-weight="750">{projects}</text>

  <path d="M28 251h444" fill="none" stroke="#83BCD5" stroke-opacity=".25"/>
  <text x="28" y="275" fill="#B2C9DA" font-size="13">Public contribution activity · Last year</text>"""
    return card(title, description, "github", icon, body, orbit_defs)


def apportion(amounts, units):
    """Round proportional shares while preserving the original total units."""
    total = sum(amounts)
    quotients = [divmod(amount * units, total) for amount in amounts]
    shares = [quotient for quotient, _ in quotients]
    remainder_order = sorted(range(len(amounts)), key=lambda index: -quotients[index][1])
    for index in remainder_order[: units - sum(shares)]:
        shares[index] += 1
    return shares


def percentage(tenths):
    return f"{tenths // 10}.{tenths % 10}%" if tenths else "<0.1%"


def svg_units(milliunits):
    return f"{milliunits // 1000}.{milliunits % 1000:03d}"


def distribution(languages):
    ranked = sorted(
        ((name, size) for name, size in languages.items() if size),
        key=lambda item: (-item[1], item[0].casefold(), item[0]),
    )
    grouped = len(ranked) > MAX_LANGUAGE_ROWS
    displayed = ranked
    if grouped:
        split_at = MAX_LANGUAGE_ROWS - 1
        displayed = ranked[:split_at] + [("Other", sum(size for _, size in ranked[split_at:]))]
    amounts = [size for _, size in displayed]
    rows = []
    segments = []
    summaries = []
    offset = 28_000
    for index, ((name, _), share, width) in enumerate(
        zip(displayed, apportion(amounts, 1000), apportion(amounts, BAR_WIDTH * 1000))
    ):
        y = 93 + index * 28
        color = LANGUAGE_COLORS.get(name, FALLBACK_COLORS[index])
        if grouped and index == len(displayed) - 1:
            color = "#8BA5C5"
        visible_name = name if len(name) <= 27 else name[:26] + "…"
        label = percentage(share)
        w = svg_units(width)
        summaries.append(f"{name}: {label}")
        rows.append(f"""  <circle cx="32" cy="{y - 4}" r="3.5" fill="{color}"/>
  <text x="43" y="{y}" fill="#E4F2FC" font-size="14" font-weight="600">{escape(visible_name)}</text>
  <text x="472" y="{y}" fill="#F5F9FF" text-anchor="end" font-size="13" font-weight="650">{escape(label)}</text>
  <rect x="28" y="{y + 6}" width="{BAR_WIDTH}" height="5" rx="2.5" fill="#233A4D"/>
  <rect class="still" x="28" y="{y + 6}" width="{w}" height="5" rx="2.5" fill="{color}"/>
  <rect class="motion" x="28" y="{y + 6}" width="{w}" height="5" rx="2.5" fill="{color}">
    <animate attributeName="width" from="0" to="{w}" begin="{index * .07:.2f}s" dur=".72s"
             calcMode="spline" keyTimes="0;1" keySplines=".23 .62 .31 1" fill="freeze"/>
  </rect>""")
        segments.append(f'    <rect x="{svg_units(offset)}" y="246" width="{w}" height="10" fill="{color}"/>')
        offset += width
    rows.append("""  <text x="28" y="237" fill="#BFD8E8" font-size="13" font-weight="600">Combined distribution</text>
  <g clip-path="url(#languages-distribution)">""")
    rows.extend(segments)
    rows.append("  </g>")
    description = "Programming language shares by collected bytes. " + ", ".join(summaries) + "."
    if grouped:
        description += " Other combines the remaining programming languages."
    return "\n".join(rows), description


def languages_card(snapshot):
    icon = """  <path d="M39 35.5 34.5 40 39 44.5 M49 35.5 53.5 40 49 44.5 M46 33 42 47" fill="none"
        stroke="#8CE9F9" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"""
    title = "Programming Languages"
    extra_defs = ""
    if snapshot is not None and snapshot["language_total_bytes"]:
        body, description = distribution(snapshot["language_bytes"])
        extra_defs = """    <clipPath id="languages-distribution">
      <rect x="28" y="246" width="444" height="10" rx="5"/>
    </clipPath>"""
    else:
        heading, detail = (
            ("Language data unavailable", "Waiting for a verified statistics snapshot.")
            if snapshot is None
            else ("No programming language bytes recorded", "The collected repositories contain no qualifying bytes.")
        )
        description = f"{heading}. {detail}"
        body = f"""  <rect x="28" y="91" width="444" height="153" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="250" y="162" fill="#F5F9FF" text-anchor="middle" font-size="18" font-weight="700">{heading}</text>
  <text x="250" y="189" fill="#BBD5E5" text-anchor="middle" font-size="13">{detail}</text>"""
    body += '\n  <text x="28" y="278" fill="#B2C9DA" font-size="13">Shares by programming language bytes</text>'
    return card(title, description, "languages", icon, body, extra_defs)


def traffic_data(traffic):
    """Validate the chart data before writing any traffic totals to the card."""
    start = utc_date(traffic.get("window_start"), "Traffic window start")
    end = utc_date(traffic.get("window_end_exclusive"), "Traffic window end")
    days = (end - start).days
    if start.time() != time.min or end.time() != time.min or not 14 <= days <= 16:
        raise ValueError("Traffic must cover 14 to 16 UTC date buckets across the reported windows.")
    rows = traffic.get("daily")
    totals = traffic.get("totals")
    if not isinstance(rows, list) or len(rows) != days or not isinstance(totals, dict):
        raise ValueError("Traffic totals or daily rows are missing.")
    dates = [start.date() + timedelta(days=index) for index in range(days)]
    series = {"views": [], "clones": []}
    for row, date in zip(rows, dates):
        if not isinstance(row, dict) or row.get("date") != date.isoformat():
            raise ValueError("Traffic dates must be consecutive and ordered.")
        for key in series:
            series[key].append(count(row.get(key), f"Daily {key}"))
    totals = {key: count(totals.get(key), label) for key, label, _ in TRAFFIC_METRICS}
    if (
        any(totals[key] != sum(values) for key, values in series.items())
        or totals["summed_repository_unique_visitors"] > totals["views"]
        or totals["summed_repository_unique_cloners"] > totals["clones"]
    ):
        raise ValueError("Traffic counts are inconsistent.")
    return totals, dates, series


def traffic_chart(dates, series):
    left, right, top, bottom = 105, 944, 202, 321
    peak = max(max(values) for values in series.values())
    target = max(1, (peak + 3) // 4)
    magnitude = 10 ** (len(str(target)) - 1)
    step = next(multiple * magnitude for multiple in (1, 2, 5, 10) if multiple * magnitude >= target)
    ticks = max(1, (peak + step - 1) // step)
    ceiling = ticks * step
    positions = [left + index * (right - left) / (len(dates) - 1) for index in range(len(dates))]

    chart = ['  <g fill="#BBD5E5" font-size="13">']
    for index in range(ticks + 1):
        y = bottom - index * (bottom - top) / ticks
        opacity = ".52" if index == 0 else ".22"
        value = index * step
        digits = str(value)
        label = f"{value:,}" if value < 1_000_000 else f"{digits[0]}.{digits[1]}e{len(digits) - 1}"
        chart.append(f"""    <path d="M{left} {y:.2f}H{right}" stroke="#60839C" stroke-opacity="{opacity}"/>
    <text x="91" y="{y + 4:.2f}" text-anchor="end">{label}</text>""")
    for x, date in zip(positions, dates):
        chart.append(f'    <text x="{x:.2f}" y="344" text-anchor="middle">{date:%b %d}</text>')
    chart.append("  </g>")

    traces = []
    for key, _, color in TRAFFIC_METRICS:
        if key not in series:
            continue
        points = " ".join(
            f"{x:.2f},{bottom - value / ceiling * (bottom - top):.2f}"
            for x, value in zip(positions, series[key])
        )
        dash = ' stroke-dasharray="6 5"' if key == "clones" else ""
        traces.append(f'    <polyline points="{points}" stroke="{color}"{dash}/>')
    lines = "\n".join(traces)
    chart.append(f"""  <g class="still" fill="none" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
{lines}
  </g>
  <g class="motion" clip-path="url(#traffic-chart-reveal)" fill="none" stroke-width="2.5"
     stroke-linecap="round" stroke-linejoin="round">
{lines}
  </g>""")
    return "\n".join(chart)


def repository_traffic_card(snapshot, *, previous=None):
    snapshot = snapshot or {}
    traffic = snapshot.get("repository_traffic")
    traffic = traffic if isinstance(traffic, dict) else {}
    status = traffic.get("status")
    eligible = traffic.get("public_repository_count")
    covered = traffic.get("covered_repository_count")
    has_coverage = type(eligible) is type(covered) is int and 0 <= covered <= eligible
    coverage = "Repository coverage unavailable"
    if has_coverage:
        coverage = f"{covered:,} of {eligible:,} public repos covered"
    elif type(snapshot.get("public_repository_count")) is int:
        coverage += f' · {snapshot["public_repository_count"]:,} public repos'

    totals = None
    if has_coverage and (
        (status == "complete" and covered == eligible) or (status == "partial" and 0 < covered < eligible)
    ):
        try:
            totals, dates, series = traffic_data(traffic)
        except ValueError:
            coverage = "Repository coverage unavailable"

    if totals is None and previous is not None:
        try:
            retained = previous.read_bytes().decode("utf-8")
            validate_svg(retained, size=TRAFFIC_SIZE)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, ET.ParseError):
            print("Previous Repository Traffic SVG could not be validated. Rendering the unavailable card.",
                  file=sys.stderr)
        else:
            print("Current traffic data unavailable. Retaining the previous Repository Traffic SVG.",
                  file=sys.stderr)
            return retained

    indicator = "Unavailable"
    status_color = "#C0D4E3"
    chart = """  <rect x="28" y="158" width="944" height="194" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="500" y="248" text-anchor="middle" fill="#F5F9FF" font-size="20" font-weight="650">Traffic data unavailable</text>
  <text x="500" y="275" text-anchor="middle" fill="#BBD5E5" font-size="15">Daily traffic will appear when a valid snapshot is available.</text>"""
    chart_defs = ""
    summary = "Traffic data unavailable."
    if totals is not None:
        indicator, status_color = ("Partial data", "#F1CE89") if status == "partial" else ("Complete", "#8CDEB1")
        chart = f"""  <rect x="28" y="158" width="944" height="194" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="48" y="182" fill="#D6E8F4" font-size="14" font-weight="650">Daily traffic · {len(dates)} UTC dates</text>
  <path d="M774 177h21" stroke="#8CE9F9" stroke-width="2.5" stroke-linecap="round"/>
  <text x="804" y="182" fill="#D6E8F4" font-size="14">Views</text>
  <path d="M867 177h21" stroke="#8CDEB1" stroke-width="2.5" stroke-dasharray="6 5" stroke-linecap="round"/>
  <text x="897" y="182" fill="#D6E8F4" font-size="14">Clones</text>
""" + traffic_chart(dates, series)
        chart_defs = """    <clipPath id="traffic-chart-reveal">
      <rect x="101" y="197" width="847" height="130">
        <animate attributeName="width" from="0" to="847" dur="1.1s" fill="freeze"/>
      </rect>
    </clipPath>
"""
        metrics = ", ".join(f"{label.lower()}: {totals[key]:,}" for key, label, _ in TRAFFIC_METRICS)
        summary = f"{indicator}. {dates[0]:%b %d} to {dates[-1]:%b %d, %Y} (UTC). {metrics}."

    tiles = []
    for index, (key, label, color) in enumerate(TRAFFIC_METRICS):
        x = 28 + index * 240
        value = f"{totals[key]:,}" if totals is not None else "—"
        size = min(27, max(1, 320 // len(value)))
        tiles.append(f"""  <rect x="{x}" y="85" width="224" height="60" rx="10" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="{x + 16}" y="106" fill="{color}" font-size="14" font-weight="600">{label}</text>
  <text x="{x + 16}" y="133" fill="#F5F9FF" font-size="{size}" font-weight="700"
        style="font-variant-numeric: tabular-nums">{value}</text>""")
    icon = """  <path d="M33 40h5l3-7 6 14 3-7h5" fill="none" stroke="#8CE9F9"
        stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"/>"""
    defs = """    <linearGradient id="traffic-reflection" gradientUnits="userSpaceOnUse" x1="30" x2="310" y1="71" y2="71">
      <stop stop-color="#8CE9F9" stop-opacity="0"/>
      <stop offset=".35" stop-color="#8CE9F9" stop-opacity=".5"/>
      <stop offset="1" stop-color="#8CE9F9" stop-opacity="0"/>
    </linearGradient>
""" + chart_defs
    note = "Unique counts are summed per repository; people may be counted more than once."
    schedule = "Scheduled every 6 hours"
    description = f"{summary} {coverage}. {note} {schedule}."
    metric_tiles = "\n".join(tiles)
    body = f"""  <text x="972" y="36" text-anchor="end" fill="{status_color}" font-size="14" font-weight="700">{indicator}</text>
  <text x="972" y="54" text-anchor="end" fill="#BBD5E5" font-size="13">{coverage}</text>
  <path class="motion" d="M30 71h280" stroke="url(#traffic-reflection)" stroke-width="1.5" opacity=".3">
    <animate attributeName="opacity" values=".3;.85;.3;.3" keyTimes="0;.18;.36;1" dur="12s" repeatCount="indefinite"/>
  </path>
{metric_tiles}
{chart}
  <path d="M28 364h944" fill="none" stroke="#81CFE6" stroke-opacity=".24"/>
  <text x="28" y="384" fill="#BBD5E5" font-size="13">{note}</text>
  <text x="972" y="384" text-anchor="end" fill="#BBD5E5" font-size="13">{schedule}</text>"""
    return card("Repository Traffic", description, "traffic", icon, body, defs, size=TRAFFIC_SIZE)


def validate_svg(source, *, size=(WIDTH, HEIGHT)):
    root = ET.fromstring(source)
    width, height = size
    dimensions = (root.get("width"), root.get("height"), root.get("viewBox"))
    if root.tag != SVG + "svg" or dimensions != (str(width), str(height), f"0 0 {width} {height}"):
        raise ValueError("Generated card has invalid SVG dimensions.")
    elements = list(root.iter())
    ids = [node.get("id") for node in elements if node.get("id")]
    refs = set(root.get("aria-labelledby", "").split())
    for node in elements:
        attribute_names = {name.rsplit("}", 1)[-1].lower() for name in node.attrib}
        if (
            node.tag in {SVG + "script", SVG + "foreignObject", SVG + "image"}
            or attribute_names & {"href", "src"}
            or any(name.startswith("on") for name in attribute_names)
        ):
            raise ValueError("Generated card contains unsupported SVG content.")
        values = list(node.attrib.values())
        if node.tag == SVG + "style":
            values.append(node.text or "")
        for value in values:
            if "@import" in value:
                raise ValueError("Generated card contains an external stylesheet.")
            for url in re.findall(r"url\(([^)]*)\)", value):
                if not re.fullmatch(r"#[\w-]+", url):
                    raise ValueError("Generated card contains an external SVG reference.")
                refs.add(url[1:])
    if len(set(ids)) != len(ids) or not refs or not refs <= set(ids):
        raise ValueError("Generated card has invalid internal SVG references.")


def write_cards(cards, output_dir):
    if not cards:
        return
    for name, source in cards.items():
        validate_svg(source, size=TRAFFIC_SIZE if name == TRAFFIC_CARD else (WIDTH, HEIGHT))
    output_dir.mkdir(parents=True, exist_ok=True)
    # Windows replacements keep the staged file's ACL. Stage beside the final
    # cards so they inherit the output directory's permissions.
    prefix = f".profile-cards-{uuid4().hex}-"
    with ExitStack() as cleanup:
        staged = {}
        backups = {}
        for name, source in cards.items():
            target = output_dir / name
            staged[name] = output_dir / f"{prefix}{name}"
            with staged[name].open("xb") as file:
                cleanup.callback(staged[name].unlink, missing_ok=True)
                file.write(source.encode("utf-8"))
            if target.exists():
                backup = output_dir / f"{prefix}{name}.previous"
                with backup.open("xb") as file:
                    cleanup.callback(backup.unlink, missing_ok=True)
                    file.write(target.read_bytes())
                backups[name] = backup

        published = []
        try:
            for name in cards:
                os.replace(staged[name], output_dir / name)
                published.append(name)
        except OSError:
            for name in reversed(published):
                if name in backups:
                    os.replace(backups[name], output_dir / name)
                else:
                    (output_dir / name).unlink()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input", type=Path, help="Verified profile-stats.json snapshot")
    mode.add_argument("--initialize", action="store_true", help="Create missing unavailable cards")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "assets", help="Target directory")
    parser.add_argument(
        "--previous-traffic-card", type=Path,
        help="Traffic SVG to retain on missing or invalid data (defaults to the copy in the output directory)",
    )
    args = parser.parse_args()
    try:
        snapshot = None if args.initialize else read_snapshot(args.input)
        cards = dict(zip(CARD_NAMES, (github_card(snapshot), languages_card(snapshot))))
        previous = args.previous_traffic_card or args.output_dir / TRAFFIC_CARD
        cards[TRAFFIC_CARD] = repository_traffic_card(snapshot, previous=previous)
        if args.initialize:
            cards = {name: source for name, source in cards.items() if not (args.output_dir / name).exists()}
        write_cards(cards, args.output_dir)
    except (OSError, ValueError, ET.ParseError) as error:
        print(f"Profile statistics rendering failed: {error}", file=sys.stderr)
        return 1
    if cards:
        print(f"Wrote {', '.join(cards)} in {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

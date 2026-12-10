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
    if start != midnight - timedelta(days=365) or end != midnight - timedelta(seconds=1):
        raise ValueError("The contribution window must cover the preceding 365 complete UTC days.")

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


def card(title, description, prefix, icon, body, extra_defs=""):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}"
     viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-labelledby="{prefix}-title {prefix}-description">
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
{extra_defs}
  </defs>
  <rect x="1" y="1" width="498" height="298" rx="18" fill="url(#{prefix}-background)"/>
  <rect x="1" y="1" width="498" height="298" rx="18" fill="url(#{prefix}-halo)"/>
  <rect x="1" y="1" width="498" height="298" rx="18"
        fill="none" stroke="url(#{prefix}-edge)" stroke-width="1.5"/>
  <path d="M25 3h450" fill="none" stroke="#D3F8FF" stroke-opacity=".14" stroke-linecap="round"/>
  <rect x="26" y="22" width="36" height="36" rx="9" fill="#091625" stroke="#416A81"/>
{icon}
  <text x="74" y="47" fill="#F5F9FF" font-size="21" font-weight="700">{escape(title)}</text>
  <path d="M28 71h444" fill="none" stroke="#81CFE6" stroke-opacity=".24"/>
  <path d="M28 71h33" fill="none" stroke="#73E3F8" stroke-opacity=".86" stroke-width="2" stroke-linecap="round"/>
{body}
</svg>
"""


def github_card(snapshot):
    title = "Muhammad Mehdi's GitHub"
    icon = f'  <path transform="translate(32 28)" fill="#FFFFFF" d="{GITHUB_ICON}"/>'
    if snapshot is None:
        contribution, repositories, projects = ("Unavailable",) * 3
        description = "GitHub statistics unavailable. Waiting for a verified statistics snapshot."
    else:
        contribution = f'{snapshot["contributions"]["total"]:,}'
        repositories = f'{snapshot["public_repository_count"]:,}'
        projects = f'{snapshot["public_code_project_count"]:,}'
        description = (
            f"{contribution} contributions in the last year. {repositories} public repositories. "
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
    <circle cx="132" cy="158" r="67" transform="rotate(-118 132 158)" fill="none"
            stroke="#72E4FC" stroke-opacity=".72" stroke-width="2.2" stroke-linecap="round"
            stroke-dasharray="33 387.973"/>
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
  <text x="28" y="275" fill="#B2C9DA" font-size="13">Contribution activity · Last year</text>"""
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
    icon = """  <path d="m41 35-5 5 5 5m6-10 5 5-5 5m-2-12-2 14" fill="none"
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


def validate_svg(source):
    root = ET.fromstring(source)
    dimensions = (root.get("width"), root.get("height"), root.get("viewBox"))
    if root.tag != SVG + "svg" or dimensions != (str(WIDTH), str(HEIGHT), f"0 0 {WIDTH} {HEIGHT}"):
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
    for source in cards.values():
        validate_svg(source)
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
    args = parser.parse_args()
    try:
        snapshot = None if args.initialize else read_snapshot(args.input)
        cards = dict(zip(CARD_NAMES, (github_card(snapshot), languages_card(snapshot))))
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

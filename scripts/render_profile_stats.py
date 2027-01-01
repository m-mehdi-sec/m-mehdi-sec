#!/usr/bin/env python3
"""Render self-contained SVG cards from a profile statistics snapshot."""

import argparse
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta, timezone
from math import hypot
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unicodedata
from uuid import uuid4
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

if __package__:
    from .collect_profile_stats import (COLLECTION_DEADLINE_SECONDS, MAX_TRAFFIC_BUCKETS,
                                        traffic_freshness, write_snapshot)
    from .profile_projects import REPOSITORY_NAME, displayed_projects, replace_project_links, validated_projects
    from .profile_activity import displayed_activity, replace_activity_links, validated_activity
    from .profile_engineering import validated_engineering
    from .profile_engineering_evidence import validate_catalog_item
    from .profile_json import read_json_file
    from .profile_engineering_history import (HISTORY_FILE, history_bytes, read_history, updated_history,
                                              validated_inventory)
else:
    from collect_profile_stats import (COLLECTION_DEADLINE_SECONDS, MAX_TRAFFIC_BUCKETS,
                                       traffic_freshness, write_snapshot)
    from profile_projects import REPOSITORY_NAME, displayed_projects, replace_project_links, validated_projects
    from profile_activity import displayed_activity, replace_activity_links, validated_activity
    from profile_engineering import validated_engineering
    from profile_engineering_evidence import validate_catalog_item
    from profile_json import read_json_file
    from profile_engineering_history import (HISTORY_FILE, history_bytes, read_history, updated_history,
                                             validated_inventory)


ROOT = Path(__file__).resolve().parents[1]
SVG = "{http://www.w3.org/2000/svg}"
WIDTH = 500
HEIGHT = 300
BAR_WIDTH = WIDTH - 56
MAX_LANGUAGE_ROWS = 5
CARD_NAMES = ("github-stats.svg", "languages.svg")
TRAFFIC_CARD = "repository-traffic.svg"
TRAFFIC_SIZE = (1000, 400)
DASHBOARD_CARD = "security-project-dashboard.svg"
DASHBOARD_WIDTH = 680
ACTIVITY_CARD = "live-development-activity.svg"
ACTIVITY_WIDTH = 680

# Full-width typography normalized from Repository Traffic (1000-unit SVG)
# to the 680-unit dashboard viewBox, rounded to practical SVG units.
FULL_WIDTH_HEADING_SIZE = 14.3
FULL_WIDTH_BODY_SIZE = 9.5
FULL_WIDTH_METADATA_SIZE = 9

# GitHub's wide desktop profile has an approximately 846 CSS-pixel README
# column and 14px f5 body text. 11.25 SVG units match that text at 846/680 scale.
PROJECT_DESCRIPTION_SIZE = 11.25
PROJECT_NAME_SIZE = 16
PROJECT_VALUE_SIZE = 11
PROJECT_METADATA_SIZE = 10
TRAFFIC_METRICS = (
    ("views", "Views", "#8CE9F9"),
    ("summed_repository_unique_visitors", "Summed unique visitors", "#BBD5E5"),
    ("clones", "Clones", "#8CDEB1"),
    ("summed_repository_unique_cloners", "Summed unique cloners", "#BBD5E5"),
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
    "PowerShell": "#012456",
    "Python": "#3572A5",
    "Ruby": "#CC342D",
    "Rust": "#DEA584",
    "Shell": "#89E051",
    "Swift": "#F05138",
    "TypeScript": "#3178C6",
}
LANGUAGE_OUTLINES = {
    "PowerShell": "#527AA6",
    "Python": "#619AC7",
    "Shell": "#B4F18E",
}
FALLBACK_COLORS = ("#62D9E7", "#B6A1F2", "#EB9CBC", "#72CCAA", "#E0BC66")


def count(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer.")
    return value


def utc_date(value, field):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value
    ):
        raise ValueError(f"{field} must be a UTC timestamp.")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read_snapshot(path, *, isolate_optional=False):
    snapshot = read_json_file(path)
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
    if isolate_optional:
        return isolate_optional_observations(snapshot)
    validated_projects(snapshot)
    validated_activity(snapshot)
    return snapshot


def isolate_optional_observations(snapshot):
    """Invalid project or activity metadata must not prevent base publication."""
    snapshot = snapshot.copy()
    for key, validate in (("projects", validated_projects), ("development_activity", validated_activity)):
        try:
            validate(snapshot)
        except (ValueError, TypeError, KeyError):
            snapshot[key] = {"schema_version": 1, "status": "unavailable"}
    return snapshot


def publication_engineering(snapshot, projects):
    """Return independently validated public engineering data and inventory."""
    try:
        inventory = validated_inventory(snapshot, projects=projects)
    except (ValueError, TypeError, KeyError):
        return None, None
    try:
        engineering = validated_engineering(snapshot)
        if engineering is not None and engineering["items"] is not None:
            if projects is not None and {item["name"] for item in engineering["items"]} != {item["name"] for item in projects}:
                raise ValueError("Engineering inventory differs from projects.")
            for item in engineering["items"]:
                validate_catalog_item(item)
        validated_inventory(snapshot, projects=projects, engineering=engineering)
    except (ValueError, TypeError, KeyError):
        engineering = None
    return engineering, inventory


def texture_defs(width, height, radius, accent="#61BEE0", *, clearance=None):
    """Keep the hero's grid self-contained in each SVG."""
    return f"""    <pattern id="profile-grid" width="24" height="24" patternUnits="userSpaceOnUse">
      <path d="M24 0H0V24" fill="none" stroke="{accent}" stroke-opacity=".095"/>
      <circle cx="0" cy="0" r="1.25" fill="{accent}" fill-opacity=".15"/>
    </pattern>
    <clipPath id="profile-texture-clip">
      <rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="{radius}"/>
    </clipPath>
{circuit_signal_defs()}
{statistics_circuit_mask(width, height) if clearance is None else clearance}"""


def circuit_signal_defs():
    return """    <radialGradient id="profile-signal-glow">
      <stop stop-color="#75EAFF" stop-opacity=".45"/>
      <stop offset="1" stop-color="#75EAFF" stop-opacity="0"/>
    </radialGradient>"""


def statistics_circuit_mask(width, height):
    # The central content areas and the footer remain reserved for data, including
    # values and language names that may change on later scheduled updates.
    if (width, height) == TRAFFIC_SIZE:
        areas = ((24, 18, 280, 44), (600, 23, 378, 39),
                 (24, 80, 952, 276), (27, 372, 949, 17))
    else:
        areas = ((24, 18, 370, 44), (24, 80, 452, 203))
    exclusions = '\n'.join(f'      <rect x="{x}" y="{y}" width="{w}" height="{h}" fill="black"/>'
                           for x, y, w, h in areas)
    return f"""    <mask id="profile-statistics-clearance" maskUnits="userSpaceOnUse" maskContentUnits="userSpaceOnUse"
          x="0" y="0" width="{width}" height="{height}" style="mask-type: luminance">
      <rect width="{width}" height="{height}" fill="white"/>
{exclusions}
    </mask>"""


def circuit_path(points):
    return "M" + "L".join(f"{x} {y}" for x, y in points)


def circuit_signal_layer(routes, *, phase=0, core_radius=1.4, glow_radius=3.2,
                         mask=None, indent="  "):
    """The hero's signal-arrival cycle, scaled to each component's geometry.

    A route is (points, node_radius). Its last point is the static node center.
    All three animations share a cycle and phase; the particle stops at arrival.
    """
    speeds = (17, 19, 15, 21, 16, 20, 18, 22)
    signals = []
    for index, (points, node_radius) in enumerate(routes):
        length = sum(hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))
        travel = round(max(4 + .35 * (index % 3), length / speeds[(index + phase) % len(speeds)]), 1)
        begin = -round(travel * (.17 + ((index * 37 + phase * 11) % 67) / 100), 1)
        merged = travel + .15
        held = merged + .45
        faded = held + .80
        cycle = round(faded + .20, 1)

        def key_times(*times):
            return ";".join(f"{value / cycle:.8f}".rstrip("0").rstrip(".") for value in times)

        timing = f'dur="{cycle:g}s" begin="{begin:g}s" repeatCount="indefinite"'
        x, y = points[-1]
        signals.append(f"""  <g>
    <g opacity="0">
      <animateMotion path="{circuit_path(points)}" calcMode="linear"
                     keyPoints="0;1;1" keyTimes="{key_times(0, travel, cycle)}"
                     {timing}/>
      <animate attributeName="opacity" values="0;.85;.85;0;0"
               keyTimes="{key_times(0, travel * .15, travel, merged, cycle)}"
               {timing}/>
      <circle r="{glow_radius:g}" fill="url(#profile-signal-glow)"/>
      <circle r="{core_radius:g}" fill="#8DF9FF"/>
    </g>
    <g transform="translate({x} {y})" opacity="0">
      <animate attributeName="opacity" values="0;0;.85;.85;0;0"
               keyTimes="{key_times(0, travel, merged, held, faded, cycle)}"
               {timing}/>
      <circle r="{node_radius + 1.8:g}" fill="url(#profile-signal-glow)"/>
      <circle r="{node_radius:g}" fill="#75EAFF"/>
      <circle r="{core_radius:g}" fill="#8DF9FF"/>
    </g>
  </g>""")
    mask_attr = f' mask="url(#{mask})"' if mask else ""
    layer = '\n'.join([
        '<!-- Circuit arrival: .15s merge, .45s hold, .80s fade, .20s dark reset. -->',
        '<g id="profile-circuit-motion" class="motion" clip-path="url(#profile-texture-clip)"'
        f' aria-hidden="true"{mask_attr}>',
        *signals,
        '</g>',
    ])
    return '\n'.join(indent + line for line in layer.splitlines())


def base_circuit_routes(width, height):
    """The four original profile corner traces, in traversal order."""
    return [
        ((-1, height - 22), (19, height - 22), (29, height - 32), (47, height - 32)),
        ((-1, height - 12), (41, height - 12), (50, height - 21), (69, height - 21)),
        ((width + 1, 12), (width - 37, 12), (width - 45, 20), (width - 71, 20)),
        ((width + 1, 22), (width - 15, 22), (width - 27, 34), (width - 50, 34)),
    ]


def statistics_circuit_routes(width, height, component):
    """Keep animated traces in the clear gutters outside metrics and charts."""
    original = base_circuit_routes(width, height)
    if component == "traffic":
        added = [
            ((-1, 15), (16, 15), (23, 8), (142, 8)),
            ((315, -1), (315, 8), (325, 18), (440, 18)),
            ((-1, 82), (9, 82), (18, 91), (18, 145)),
            ((-1, 165), (8, 165), (18, 175), (18, 230)),
            ((-1, 245), (8, 245), (18, 255), (18, 326)),
            ((1001, 82), (991, 82), (982, 91), (982, 145)),
            ((1001, 165), (992, 165), (982, 175), (982, 230)),
            ((1001, 245), (992, 245), (982, 255), (982, 326)),
            ((-1, 394), (20, 394), (23, 391), (160, 391)),
            ((1001, 394), (980, 394), (977, 391), (840, 391)),
        ]
        # The second bottom-left and top-right nodes are in the footer/status text.
        animated = [original[0], original[2], *added]
    else:
        # Both 500px cards keep their data inside the same 28px side margins.
        # Vary the mid-card trace lengths to suit the ring and language rows.
        middle = 136 if component == "github" else 150
        added = [
            ((-1, 15), (16, 15), (23, 8), (110, 8)),
            ((-1, 84), (10, 84), (20, 94), (20, middle)),
            ((-1, 224), (9, 224), (18, 215), (18, middle + 42)),
            ((-1, 294), (18, 294), (24, 288), (154, 288)),
            ((501, 99), (489, 99), (480, 108), (480, middle + 19)),
            ((501, 245), (489, 245), (480, 254), (480, 286)),
        ]
        # The two original lower-left nodes sit behind the footer text.
        animated = [original[2], original[3], *added]
    return original + added, animated


def texture_layer(width, height, accent="#61BEE0", *, opacity=".66", component="github"):
    traces, animated = statistics_circuit_routes(width, height, component)
    phases = {"github": 0, "languages": 3, "traffic": 6}
    return render_circuit_texture(width, height, traces, animated, accent=accent, opacity=opacity,
                                  phase=phases[component], mask="profile-statistics-clearance")


def render_circuit_texture(width, height, traces, animated, *, accent="#61BEE0", opacity=".66",
                           phase=0, mask):
    paths = '\n'.join(f'      <path d="{circuit_path(points)}"/>' for points in traces)
    nodes = '\n'.join(f'      <circle cx="{points[-1][0]}" cy="{points[-1][1]}" r="1.6"/>'
                      for points in traces)
    signals = circuit_signal_layer([(points, 1.6) for points in animated], phase=phase, mask=mask)
    return f"""  <g clip-path="url(#profile-texture-clip)" aria-hidden="true" opacity="{opacity}">
    <rect width="{width}" height="{height}" fill="url(#profile-grid)"/>
    <g fill="none" stroke="{accent}" stroke-opacity=".29" stroke-linecap="round">
{paths}
    </g>
    <g fill="{accent}" fill-opacity=".53">
{nodes}
    </g>
  </g>
{signals}"""


def card(title, description, prefix, icon, body, extra_defs="", *, size=(WIDTH, HEIGHT),
         title_size=21, title_weight=700):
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
{texture_layer(width, height, component=prefix)}
  <rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="18"
        fill="none" stroke="url(#{prefix}-edge)" stroke-width="1.5"/>
  <path d="M25 3h{width - 50}" fill="none" stroke="#D3F8FF" stroke-opacity=".14" stroke-linecap="round"/>
  <rect x="26" y="22" width="36" height="36" rx="9" fill="#091625" stroke="#416A81"/>
{icon}
  <text x="74" y="47" fill="#F5F9FF" font-size="{title_size}" font-weight="{title_weight}">{escape(title)}</text>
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
            f"{contribution} GitHub contributions in the last year. {repositories} public repositories. "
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
  <text x="28" y="275" fill="#B2C9DA" font-size="13">GitHub contribution activity · Last year</text>"""
    return card(title, description, "github", icon, body, orbit_defs, title_weight=500)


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


def language_bar_motion(index, y, width, color, stroke):
    """One staggered fill and a signal whose translation uses the same easing."""
    begin = f"{.08 + index * .20:.2f}s"
    duration = .78
    fade_duration = .18
    fill_timing = (f'begin="{begin}" dur="{duration:g}s" calcMode="spline" '
                   'keyTimes="0;1" keySplines=".23 .62 .31 1" fill="freeze"')
    w = svg_units(width)
    bar = f'''  <rect class="motion" x="28" y="{y}" width="0" height="5" rx="2.5" fill="{color}"{stroke}>
    <animate attributeName="width" from="0" to="{w}" {fill_timing}/>
  </rect>'''
    if not width:
        return bar

    # A positive but subpixel share gets a proportionally tiny signal. Never
    # enlarge the bar or add a moving signal to a zero-width calculated share.
    cy = y + 2.5
    end = svg_units(28_000 + width)
    glow = min(3.8, width / 1000)
    core = min(1.4, width / 2000)
    signal_duration = duration + fade_duration
    arrival = duration / signal_duration
    return bar + f'''
  <g class="motion" opacity="0" transform="translate(28 {cy:g})" aria-hidden="true">
    <animateTransform attributeName="transform" type="translate" from="28 {cy:g}" to="{end} {cy:g}"
                      {fill_timing}/>
    <animate attributeName="opacity" values="0;.85;.85;0" keyTimes="0;.1;{arrival:.8f};1"
             begin="{begin}" dur="{signal_duration:g}s" fill="freeze"/>
    <circle r="{glow:g}" fill="url(#profile-signal-glow)"/>
    <circle r="{core:g}" fill="#8DF9FF"/>
  </g>'''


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
        outline = LANGUAGE_OUTLINES.get(name)
        stroke = f' stroke="{outline}" stroke-width="0.8"' if outline else ""
        visible_name = name if len(name) <= 27 else name[:26] + "…"
        label = percentage(share)
        w = svg_units(width)
        summaries.append(f"{name}: {label}")
        rows.append(f"""  <circle cx="32" cy="{y - 4}" r="3.5" fill="{color}"{stroke}/>
  <text x="43" y="{y}" fill="#E4F2FC" font-size="13" font-weight="500">{escape(visible_name)}</text>
  <text x="472" y="{y}" fill="#F5F9FF" text-anchor="end" font-size="13" font-weight="400">{escape(label)}</text>
  <rect x="28" y="{y + 6}" width="{BAR_WIDTH}" height="5" rx="2.5" fill="#233A4D"/>
  <rect class="still" x="28" y="{y + 6}" width="{w}" height="5" rx="2.5" fill="{color}"{stroke}/>
{language_bar_motion(index, y + 6, width, color, stroke)}""")
        segments.append(f'    <rect x="{svg_units(offset)}" y="246" width="{w}" height="10" fill="{color}"/>')
        offset += width
    rows.append("""  <text x="28" y="237" fill="#BFD8E8" font-size="13" font-weight="400">Combined distribution</text>
  <g clip-path="url(#languages-distribution)">""")
    rows.extend(segments)
    rows.append(f"""  </g>
  <rect x="28" y="246" width="{BAR_WIDTH}" height="10" rx="5" fill="none" stroke="#527AA6" stroke-width="0.8"/>""")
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
  <text x="250" y="162" fill="#F5F9FF" text-anchor="middle" font-size="16" font-weight="500">{heading}</text>
  <text x="250" y="189" fill="#BBD5E5" text-anchor="middle" font-size="13">{detail}</text>"""
    body += '\n  <text x="28" y="278" fill="#B2C9DA" font-size="12" font-weight="400">Shares by programming language bytes</text>'
    return card(title, description, "languages", icon, body, extra_defs, title_size=19, title_weight=500)


def aggregate_traffic_reports(traffic, today):
    """Validate private per-repository reports and keep only displayed aggregates."""
    reports = traffic.get("repositories")
    if type(traffic.get("schema_version")) is not int or traffic["schema_version"] != 2 or not isinstance(reports, list):
        raise ValueError("Per-repository traffic reports are missing.")
    eligible = count(traffic.get("public_repository_count"), "Traffic public repositories")
    covered = count(traffic.get("covered_repository_count"), "Traffic covered repositories")
    if len(reports) != eligible or not 0 < covered <= eligible:
        raise ValueError("Traffic repository count is inconsistent.")
    names = set()
    endpoints = {"views": [], "clones": []}
    for report in reports:
        name = report.get("repository") if isinstance(report, dict) else None
        if (not isinstance(name, str) or not REPOSITORY_NAME.fullmatch(name)
                or name in {".", ".."} or name.casefold() in names):
            raise ValueError("Invalid or duplicate traffic repository.")
        names.add(name.casefold())
        issues = report.get("issues")
        if not isinstance(issues, dict):
            raise ValueError("Traffic repository issues are missing.")
        if issues:
            continue
        for metric, windows in endpoints.items():
            endpoint = report.get(metric)
            daily = endpoint.get("daily") if isinstance(endpoint, dict) else None
            if not isinstance(daily, dict) or not daily or len(daily) > MAX_TRAFFIC_BUCKETS:
                raise ValueError("Daily traffic observations are missing or invalid.")
            if any(not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                   for day in daily):
                raise ValueError("Traffic observations require ISO calendar dates.")
            values = {date.fromisoformat(day): count(value, f"Daily {metric}") for day, value in daily.items()}
            first, last = min(values), max(values)
            if (last - first).days >= MAX_TRAFFIC_BUCKETS or last > today or traffic_freshness(last, today):
                raise ValueError("Traffic observation dates are outside the allowed window.")
            total = count(endpoint.get("count"), metric)
            uniques = count(endpoint.get("uniques"), f"Unique {metric}")
            if sum(values.values()) != total or uniques > total:
                raise ValueError("Traffic counts are inconsistent.")
            windows.append((total, uniques, values))

    if len(endpoints["views"]) != covered:
        raise ValueError("Traffic repository coverage is inconsistent.")
    totals = {}
    observations = []
    series = {}
    for metric, unique_key in (("views", "summed_repository_unique_visitors"),
                               ("clones", "summed_repository_unique_cloners")):
        windows = endpoints[metric]
        totals[metric] = sum(total for total, _, _ in windows)
        totals[unique_key] = sum(uniques for _, uniques, _ in windows)
        buckets = [values for _, _, values in windows]
        observations.extend(buckets)
        series[metric] = {day: sum(values[day] for values in buckets)
                          for day in buckets[0] if all(day in values for values in buckets)}

    start = min(min(buckets) for buckets in observations)
    ends = [max(buckets) for buckets in observations]
    common = all(buckets.keys() == observations[0].keys() for buckets in observations)
    return {
        "totals": totals, "first_date": start.isoformat(), "last_date": max(ends).isoformat(),
        "earliest_latest_date": min(ends).isoformat(), "shared_dates": common,
        "series": {metric: {day.isoformat(): value for day, value in points.items()}
                   for metric, points in series.items()},
    }


def traffic_calendar_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Traffic observations require ISO calendar dates.")
    return date.fromisoformat(value)


def validated_traffic_aggregate(aggregate, today):
    """Validate the public projection without exposing repository-level analytics."""
    if not isinstance(aggregate, dict) or set(aggregate) != {
        "totals", "first_date", "last_date", "earliest_latest_date", "shared_dates", "series",
    }:
        raise ValueError("Invalid aggregate traffic schema.")
    totals = aggregate["totals"]
    if not isinstance(totals, dict) or set(totals) != {key for key, _, _ in TRAFFIC_METRICS}:
        raise ValueError("Invalid aggregate traffic totals.")
    for key, value in totals.items():
        count(value, key)
    start, end, earliest_end = (traffic_calendar_date(aggregate[key]) for key in (
        "first_date", "last_date", "earliest_latest_date"))
    common = aggregate["shared_dates"]
    if (type(common) is not bool or not start <= earliest_end <= end <= today
            or (earliest_end - start).days >= MAX_TRAFFIC_BUCKETS
            or traffic_freshness(earliest_end, today)):
        raise ValueError("Invalid aggregate traffic observation window.")
    dates = [start + timedelta(days=index) for index in range((end - start).days + 1)]
    source_series = aggregate["series"]
    if not isinstance(source_series, dict) or set(source_series) != {"views", "clones"}:
        raise ValueError("Invalid aggregate traffic chart series.")
    series = {}
    for metric, unique_key in (("views", "summed_repository_unique_visitors"),
                               ("clones", "summed_repository_unique_cloners")):
        points = source_series[metric]
        if not isinstance(points, dict) or len(points) > MAX_TRAFFIC_BUCKETS:
            raise ValueError("Invalid aggregate traffic chart points.")
        values = {traffic_calendar_date(day): count(value, metric) for day, value in points.items()}
        if (any(not start <= day <= earliest_end for day in values)
                and common):
            raise ValueError("Inconsistent common traffic windows.")
        if (any(not start <= day <= end for day in values) or sum(values.values()) > totals[metric]
                or totals[unique_key] > totals[metric]):
            raise ValueError("Inconsistent aggregate traffic counts.")
        series[metric] = values
    if common and (earliest_end != end or not series["views"] or series["views"].keys() != series["clones"].keys()
                   or min(series["views"]) != start or max(series["views"]) != end
                   or any(sum(series[metric].values()) != totals[metric] for metric in series)):
        raise ValueError("Inconsistent common traffic windows.")
    scope = "Totals share reported dates" if common else "Totals sum varying windows"
    delayed = (today - earliest_end).days > 1
    provisional = end == today
    return totals, dates, series, scope, delayed, provisional


def traffic_data(traffic, today):
    if utc_date(traffic.get("observed_at"), "Traffic observation").date() != today:
        raise ValueError("Traffic observation date is inconsistent.")
    version = traffic.get("schema_version")
    if type(version) is not int or version not in {2, 3}:
        raise ValueError("Invalid traffic schema version.")
    aggregate = (aggregate_traffic_reports(traffic, today) if version == 2 else traffic.get("aggregate"))
    return validated_traffic_aggregate(aggregate, today)


def publication_traffic(snapshot):
    """Return a canonical public traffic observation, including safe unavailable states."""
    raw = snapshot.get("repository_traffic")
    traffic = raw if isinstance(raw, dict) else {}
    status = traffic.get("status")
    eligible = traffic.get("public_repository_count")
    covered = traffic.get("covered_repository_count")
    base_count = snapshot.get("public_repository_count", eligible)
    coverage_valid = type(eligible) is type(covered) is type(base_count) is int and 0 <= covered <= eligible == base_count
    complete = coverage_valid and covered > 0 and (
        (status == "complete" and covered == eligible) or (status == "partial" and covered < eligible))
    observed_at = traffic.get("observed_at", None if status in {"complete", "partial"} else snapshot.get("collected_at"))
    try:
        observed = utc_date(observed_at, "Traffic observation")
        if "collected_at" in snapshot:
            elapsed = observed - utc_date(snapshot["collected_at"], "Collection time")
            if not timedelta(0) <= elapsed <= timedelta(seconds=COLLECTION_DEADLINE_SECONDS):
                raise ValueError("Traffic observation is outside the collection window.")
        projects = snapshot.get("projects")
        if isinstance(projects, dict) and projects.get("status") == "complete":
            if observed > utc_date(projects.get("observed_at"), "Project observation"):
                raise ValueError("Traffic observation is after project collection.")
    except ValueError:
        observed = None
        observed_at = None
    result = {
        "schema_version": 3, "status": "unavailable", "observed_at": observed_at,
        "public_repository_count": base_count if type(base_count) is int and base_count >= 0 else None,
        "covered_repository_count": 0 if observed is not None and coverage_valid and covered == 0
        and status == "unavailable" else None,
    }
    if complete and observed is not None:
        try:
            if type(traffic.get("schema_version")) is not int:
                raise ValueError("Invalid traffic schema version.")
            if traffic["schema_version"] == 2:
                aggregate = aggregate_traffic_reports(traffic, observed.date())
                projects = validated_projects(snapshot)
                if projects is not None and not {p["name"].casefold() for p in projects} <= {
                    report["repository"].casefold() for report in traffic["repositories"]
                }:
                    raise ValueError("Traffic inventory does not include the qualifying projects.")
            elif traffic["schema_version"] == 3:
                aggregate = traffic.get("aggregate")
            else:
                raise ValueError("Invalid traffic schema version.")
            validated_traffic_aggregate(aggregate, observed.date())
            result.update(status=status, covered_repository_count=covered, aggregate=aggregate)
        except ValueError:
            print("Traffic snapshot could not be validated. Rendering the unavailable card.", file=sys.stderr)
    return result


def publication_snapshot(snapshot):
    """Project the validated collection onto the fields used for public rendering."""
    if "synthetic_preview" in snapshot:
        raise ValueError("Synthetic preview data is excluded from publication.")
    snapshot = isolate_optional_observations(snapshot)
    result = {key: snapshot[key] for key in (
        "schema_version", "github_login", "collected_at", "public_repository_count",
        "public_code_project_count", "language_bytes", "language_total_bytes",
    )}
    result["contributions"] = {key: snapshot["contributions"][key] for key in ("from", "to", "total")}
    result["repository_traffic"] = publication_traffic(snapshot)
    projects = validated_projects(snapshot)
    if projects is not None:
        items = []
        for project in projects:
            item = {key: project.get(key) for key in (
                "name", "url", "description", "language_bytes", "primary_language", "pushed_at", "latest_stable_release",
            )}
            if item["latest_stable_release"] is not None:
                item["latest_stable_release"] = {key: item["latest_stable_release"][key]
                                                 for key in ("tag", "published_at")}
            items.append(item)
        result["projects"] = {"schema_version": 1, "status": "complete",
                              "observed_at": snapshot["projects"]["observed_at"], "items": items}
    elif "projects" in snapshot:
        result["projects"] = {"schema_version": 1, "status": "unavailable"}
    events = validated_activity(snapshot)
    if events is not None:
        items = []
        for event in events:
            keys = ("sha", "message", "author_login", "author_type") if event["kind"] == "commit" else ("release_id", "tag")
            items.append({key: event[key] for key in ("kind", "repository", "timestamp", "url", *keys)})
        result["development_activity"] = {"schema_version": 1, "status": "complete",
                                          "observed_at": snapshot["development_activity"]["observed_at"], "items": items}
    elif "development_activity" in snapshot:
        result["development_activity"] = {"schema_version": 1, "status": "unavailable"}
    engineering, inventory = publication_engineering(snapshot, projects)
    if "engineering" in snapshot or "engineering_inventory" in snapshot:
        # Null explicitly represents invalid engineering metadata. A missing
        # section remains a legacy snapshot, and a validated unavailable
        # observation retains the collector's actual attempt timestamp.
        result["engineering"] = engineering
    if inventory is not None:
        result["engineering_inventory"] = inventory
    if "unified_publication" in snapshot:
        if snapshot["unified_publication"] not in ("rendered", "retained"):
            raise ValueError("Invalid unified publication state.")
        result["unified_publication"] = snapshot["unified_publication"]
    return result


def traffic_chart(dates, series, incomplete_dates):
    left, right, top, bottom = 105, 944, 202, 321
    peak = max((value for values in series.values() for value in values.values()), default=0)
    target = max(1, (peak + 3) // 4)
    magnitude = 10 ** (len(str(target)) - 1)
    step = next(multiple * magnitude for multiple in (1, 2, 5, 10) if multiple * magnitude >= target)
    ticks = max(1, (peak + step - 1) // step)
    ceiling = ticks * step
    positions = ([left + index * (right - left) / (len(dates) - 1) for index in range(len(dates))]
                 if len(dates) > 1 else [(left + right) / 2])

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

    if incomplete_dates:
        markers = " ".join(
            f"M{x - 9:.2f} {bottom + 6}h18"
            for x, day in zip(positions, dates) if day in incomplete_dates
        )
        chart.append(f'''  <g class="incomplete-observations" fill="none" stroke="#A0AAB5"
     stroke-opacity=".72" stroke-width="1.5" stroke-dasharray="3 3" stroke-linecap="round">
    <path d="M527 177h21"/>
    <path d="{markers}"/>
  </g>
  <text x="557" y="182" fill="#D6E8F4" font-size="14">Incomplete views or clones</text>''')

    traces = []
    for key, _, color in TRAFFIC_METRICS:
        if key not in series:
            continue
        dash = ' stroke-dasharray="6 5"' if key == "clones" else ""
        segments = []
        segment = []
        for x, day in zip(positions, dates):
            if day in series[key]:
                y = bottom - series[key][day] / ceiling * (bottom - top)
                segment.append((x, y))
            elif segment:
                segments.append(segment)
                segment = []
        if segment:
            segments.append(segment)
        for segment in segments:
            if len(segment) == 1:
                x, y = segment[0]
                traces.append(f'    <circle cx="{x:.2f}" cy="{y:.2f}" r="1.25" fill="{color}"/>')
            else:
                points = " ".join(f"{x:.2f},{y:.2f}" for x, y in segment)
                traces.append(f'    <polyline points="{points}" stroke="{color}"{dash}/>')
    if not traces:
        chart.append('  <text x="500" y="265" text-anchor="middle" fill="#BBD5E5" font-size="15">'
                     'No dates shared by all covered repositories for either metric.</text>')
    lines = "\n".join(traces)
    chart.append(f"""  <g class="still" fill="none" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
{lines}
  </g>
  <g class="motion" clip-path="url(#traffic-chart-reveal)" fill="none" stroke-width="2.5"
     stroke-linecap="round" stroke-linejoin="round">
{lines}
  </g>""")
    return "\n".join(chart)


def repository_traffic_card(snapshot):
    snapshot = snapshot or {}
    traffic = publication_traffic(snapshot)
    status = traffic.get("status")
    eligible = traffic.get("public_repository_count")
    covered = traffic.get("covered_repository_count")
    has_coverage = type(eligible) is type(covered) is int and 0 <= covered <= eligible
    coverage = "Repository coverage unavailable"
    has_coverage = has_coverage and snapshot.get("public_repository_count", eligible) == eligible
    if has_coverage:
        coverage = f"{covered:,} of {eligible:,} public repos covered"

    try:
        collected = utc_date(traffic.get("observed_at"), "Traffic collection date").date()
    except ValueError:
        collected = None

    totals = None
    if collected is not None and has_coverage and covered > 0 and (
        (status == "complete" and covered == eligible) or (status == "partial" and 0 < covered < eligible)
    ):
        try:
            totals, dates, series, scope, delayed, provisional = traffic_data(traffic, collected)
        except ValueError:
            coverage = "Repository coverage unavailable"

            print("Traffic snapshot could not be validated. Rendering the unavailable card.", file=sys.stderr)

    indicator = "Unavailable"
    status_color = "#C0D4E3"
    chart = """  <rect x="28" y="158" width="944" height="194" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="500" y="248" text-anchor="middle" fill="#F5F9FF" font-size="20" font-weight="650">Traffic data unavailable</text>
  <text x="500" y="275" text-anchor="middle" fill="#BBD5E5" font-size="15">Daily traffic will appear when a valid snapshot is available.</text>"""
    chart_defs = ""
    summary = "Traffic data unavailable."
    period = ""
    if totals is not None:
        flags = [
            f"{label} at collection"
            for active, label in ((delayed, "Delayed"), (provisional, "Provisional")) if active
        ]
        indicator = " · ".join(flags) or "Recent at collection"
        status_color = "#F1CE89" if flags or status == "partial" else "#8CDEB1"
        incomplete_dates = {day for day in dates if any(day not in values for values in series.values())}
        chart = """  <rect x="28" y="158" width="944" height="194" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="48" y="182" fill="#D6E8F4" font-size="14" font-weight="650">Daily traffic · full coverage per point</text>
  <path d="M774 177h21" stroke="#8CE9F9" stroke-width="2.5" stroke-linecap="round"/>
  <text x="804" y="182" fill="#D6E8F4" font-size="14">Views</text>
  <path d="M867 177h21" stroke="#8CDEB1" stroke-width="2.5" stroke-dasharray="6 5" stroke-linecap="round"/>
  <text x="897" y="182" fill="#D6E8F4" font-size="14">Clones</text>
""" + traffic_chart(dates, series, incomplete_dates)
        chart_defs = """    <clipPath id="traffic-chart-reveal">
      <rect x="101" y="197" width="847" height="130">
        <animate attributeName="width" from="0" to="847" dur="1.1s" fill="freeze"/>
      </rect>
    </clipPath>
"""
        metrics = ", ".join(f"{label.lower()}: {totals[key]:,}" for key, label, _ in TRAFFIC_METRICS)
        last_day = f"{dates[-1]:%b %d, %Y}"
        if dates[0] != dates[-1]:
            first_day = f"{dates[0]:%b %d}" if dates[0].year == dates[-1].year else f"{dates[0]:%b %d, %Y}"
            last_day = f"{first_day}–{last_day}"
        period = f"Reported {last_day} UTC · {scope}"
        summary = f"{indicator}. {period}. {metrics}. Unique counts are summed per repository."
        if incomplete_dates:
            summary += " Dashed marks below zero indicate incomplete views or clones."
        if provisional:
            summary += " Observations for the collection date are provisional."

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
    checked = f"Collected {collected:%b %d, %Y} UTC" if collected else "Awaiting collection"
    description = f"{summary} {coverage}. {checked}."
    metric_tiles = "\n".join(tiles)
    body = f"""  <text x="972" y="36" text-anchor="end" fill="{status_color}" font-size="14" font-weight="700">{indicator}</text>
  <text x="972" y="54" text-anchor="end" fill="#BBD5E5" font-size="13">{coverage}</text>
  <path class="motion" d="M30 71h280" stroke="url(#traffic-reflection)" stroke-width="1.5" opacity=".3">
    <animate attributeName="opacity" values=".3;.85;.3;.3" keyTimes="0;.18;.36;1" dur="12s" repeatCount="indefinite"/>
  </path>
{metric_tiles}
{chart}
  <path d="M28 364h944" fill="none" stroke="#81CFE6" stroke-opacity=".24"/>
  <text x="28" y="384" fill="#BBD5E5" font-size="13">{period}</text>
  <text x="972" y="384" text-anchor="end" fill="#BBD5E5" font-size="13">{checked}</text>"""
    return card("Repository Traffic", description, "traffic", icon, body, defs, size=TRAFFIC_SIZE, title_weight=500)


def project_character_width(ch):
    # Conservative glyph estimates keep wrapping independent of installed fonts.
    if unicodedata.combining(ch) or unicodedata.category(ch) == "Cf":
        return 0
    if unicodedata.east_asian_width(ch) in {"W", "F"}:
        return 1.15
    if ch in "MW@%#":
        return 1.08
    if ch in " ilI.,:;|!'`":
        return .32
    if ch in "ftrj":
        return .44
    if ch in "csz":
        return .52
    if ch in "mw":
        return .90
    if ch.isascii():
        return .74 if ch.isupper() else .60 if ch.isdigit() else .55
    return 1.1


def wrap_project_text(value, width, font_size):
    remaining = " ".join(value.split())
    limit = width / font_size
    lines = []
    while remaining:
        used = 0
        end = 0
        for ch in remaining:
            if used + project_character_width(ch) > limit:
                break
            used += project_character_width(ch)
            end += 1
        if end == len(remaining):
            lines.append(remaining)
            break
        end = max(1, end)
        space = remaining.rfind(" ", 0, end + 1)
        if space > 0:
            end = space
        lines.append(remaining[:end].rstrip())
        remaining = remaining[end:].lstrip()
    return lines


def project_text(lines, x, y, size, color, weight, *, step):
    return '\n'.join(f'    <text x="{x}" y="{y + i * step}" fill="{color}" '
                     f'font-size="{size}" font-weight="{weight}">{escape(line)}</text>'
                     for i, line in enumerate(lines))


def project_metadata(project):
    """The existing project row's validated metadata and publication detail."""
    release = project["latest_stable_release"]
    return (
        ("Language", project["primary_language"], None),
        ("Latest release", release["tag"] if release else "No stable release",
         "Published " + release["published_at"][:10] if release else None),
        ("Last push", project["pushed_at"][:10] if project.get("pushed_at") else "Unavailable", None),
    )


def dashboard_project_row(project, y):
    # Keep the approved wrapping estimates and baseline spacing so smaller
    # typography preserves row geometry, columns and circuit routes.
    name = wrap_project_text(project["name"], 592, 18)
    description = wrap_project_text(project.get("description") or "Description unavailable", 592, 13)
    name_y = y + 28
    description_y = name_y + (len(name) - 1) * 24 + 25
    separator_y = description_y + (len(description) - 1) * 20 + 13
    labels_y = separator_y + 17
    values_y = labels_y + 18
    columns = ((44, 142), (198, 252), (464, 172))
    content = [project_text(name, 44, name_y, PROJECT_NAME_SIZE, "#F5F9FF", 500, step=24),
               project_text(description, 44, description_y, PROJECT_DESCRIPTION_SIZE, "#BBD5E5", 400, step=20),
               f'    <path d="M44 {separator_y}H636" fill="none" stroke="#2D4B5D" stroke-opacity=".72"/>']
    bottom = values_y
    for (x, width), (label, value, published) in zip(columns, project_metadata(project)):
        wrapped = wrap_project_text(value, width, 13)
        content.append(project_text([label], x, labels_y, PROJECT_METADATA_SIZE, "#8CE9F9", 400, step=18))
        last_line = values_y + (len(wrapped) - 1) * 19
        # Keep the publication timestamp alongside a short release tag when it fits.
        # Long tags retain all their lines and receive a separate timestamp below.
        if published and len(wrapped) == 1 and (
            sum(project_character_width(ch) for ch in value) * 13 + 8
            + sum(project_character_width(ch) for ch in " " + published) * 11 <= width
        ):
            content.append(f'    <text x="{x}" y="{values_y}" fill="#F5F9FF" font-size="{PROJECT_VALUE_SIZE}" font-weight="400">'
                           f'{escape(value)}<tspan dx="8" fill="#BBD5E5" font-size="{PROJECT_METADATA_SIZE}" font-weight="400">'
                           f' {escape(published)}</tspan></text>')
        else:
            content.append(project_text(wrapped, x, values_y, PROJECT_VALUE_SIZE, "#F5F9FF", 400, step=19))
            if published:
                lines = wrap_project_text(published, width, 11)
                content.append(project_text(lines, x, last_line + 17, PROJECT_METADATA_SIZE, "#BBD5E5", 400, step=17))
                last_line += 17 + (len(lines) - 1) * 17
        bottom = max(bottom, last_line)
    height = bottom - y + 18
    row = f'''  <g>
    <rect x="28" y="{y}" width="624" height="{height}" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
{chr(10).join(content)}
  </g>'''
    return row, height


def dashboard_circuit_texture(height, rows):
    w = DASHBOARD_WIDTH
    traces = [
        ((-1, 15), (16, 15), (23, 8), (112, 8)),
        ((w + 1, 12), (w - 37, 12), (w - 45, 20), (w - 71, 20)),
        ((w + 1, 22), (w - 15, 22), (w - 27, 34), (w - 50, 34)),
        ((-1, 96), (9, 96), (18, 105), (18, 146)),
        ((w + 1, 96), (w - 9, 96), (w - 18, 105), (w - 18, 146)),
        ((-1, height - 13), (18, height - 13), (23, height - 8), (132, height - 8)),
        ((w + 1, height - 13), (w - 18, height - 13), (w - 23, height - 8), (w - 132, height - 8)),
    ]
    # Each project has an exposed gutter route. Alternate sides down the list.
    for index, (y, row_height) in enumerate(rows):
        if index % 2 == 0:
            traces.append(((-1, y + 12), (9, y + 12), (18, y + 21), (18, y + row_height - 18)))
        else:
            traces.append(((w + 1, y + 12), (w - 9, y + 12), (w - 18, y + 21),
                           (w - 18, y + row_height - 18)))
    clearance = f'''    <mask id="profile-dashboard-clearance" maskUnits="userSpaceOnUse" maskContentUnits="userSpaceOnUse"
          x="0" y="0" width="{w}" height="{height}" style="mask-type: luminance">
      <rect width="{w}" height="{height}" fill="white"/>
      <rect x="24" y="18" width="566" height="60" fill="black"/>
      <rect x="24" y="88" width="632" height="{height - 106}" fill="black"/>
    </mask>'''
    return (texture_defs(w, height, 18, clearance=clearance),
            render_circuit_texture(w, height, traces, traces, phase=5, mask="profile-dashboard-clearance"))


def project_dashboard_card(snapshot):
    projects = validated_projects(snapshot)
    selected = displayed_projects(projects or [])
    title = "Security Project Dashboard"
    display_summary = ""
    if projects is None:
        total = released = "Unavailable"
        freshness = "Project data unavailable"
        description = "Waiting for a verified project inventory."
    else:
        total = f"{len(projects):,}"
        released = f"{sum(p['latest_stable_release'] is not None for p in projects):,}"
        observed = utc_date(snapshot["projects"]["observed_at"], "Project observation")
        freshness = f"Collected {observed:%Y-%m-%d %H:%M} UTC"
        showing = f"Showing {len(selected):,} of {total} projects"
        description = f"{total} qualifying public code projects. {released} with published stable releases. {showing}. {freshness}."
        display_summary = (f'  <text x="652" y="63" text-anchor="end" fill="#BBD5E5" '
                           f'font-size="{PROJECT_METADATA_SIZE}" font-weight="400">{showing}</text>\n')
    rows = []
    geometry = []
    y = 164
    for project in selected:
        row, row_height = dashboard_project_row(project, y)
        rows.append(row)
        geometry.append((y, row_height))
        y += row_height + 14
    if not rows:
        message = "Waiting for a verified project inventory." if projects is None else "No qualifying public code projects."
        rows.append(f'''  <rect x="28" y="{y}" width="624" height="76" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="340" y="{y + 43}" text-anchor="middle" font-size="{PROJECT_DESCRIPTION_SIZE}" font-weight="400" fill="#BBD5E5">{message}</text>''')
        geometry.append((y, 76))
        y += 88
    height = y + 12
    defs, texture = dashboard_circuit_texture(height, geometry)
    metrics = []
    for x, label, value in ((28, "Qualifying code projects", total), (346, "Projects with stable releases", released)):
        metrics.append(f'''  <rect x="{x}" y="86" width="306" height="60" rx="10" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="{x + 16}" y="107" fill="#BBD5E5" font-size="{PROJECT_VALUE_SIZE}" font-weight="400">{label}</text>
  <text x="{x + 16}" y="134" fill="#F5F9FF" font-size="24" font-weight="500">{value}</text>''')
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{DASHBOARD_WIDTH}" height="{height}"
     viewBox="0 0 {DASHBOARD_WIDTH} {height}" role="img" aria-labelledby="dashboard-title dashboard-description">
  <title id="dashboard-title">{title}</title>
  <desc id="dashboard-description">{escape(description)}</desc>
  <style>
    text {{ font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; }}
    @media (prefers-reduced-motion: reduce) {{ .motion {{ display: none; }} }}
  </style>
  <defs>
    <linearGradient id="dashboard-background" x2="1" y2="1">
      <stop stop-color="#122D42"/>
      <stop offset=".46" stop-color="#0B1C2C"/>
      <stop offset="1" stop-color="#080F1D"/>
    </linearGradient>
    <linearGradient id="dashboard-edge" x2="1" y2="1">
      <stop stop-color="#6198B1"/>
      <stop offset=".5" stop-color="#28485B"/>
      <stop offset="1" stop-color="#365E72"/>
    </linearGradient>
    <radialGradient id="dashboard-halo" cx=".23" cy=".4" r=".7">
      <stop stop-color="#43BBD7" stop-opacity=".16"/>
      <stop offset="1" stop-color="#43BBD7" stop-opacity="0"/>
    </radialGradient>
{defs}
  </defs>
  <rect x="1" y="1" width="678" height="{height - 2}" rx="18" fill="url(#dashboard-background)"/>
  <rect x="1" y="1" width="678" height="{height - 2}" rx="18" fill="url(#dashboard-halo)"/>
{texture}
  <rect x="1" y="1" width="678" height="{height - 2}" rx="18" fill="none" stroke="url(#dashboard-edge)" stroke-width="1.5"/>
  <path d="M25 3h630" fill="none" stroke="#D3F8FF" stroke-opacity=".14" stroke-linecap="round"/>
  <text x="28" y="41" fill="#F5F9FF" font-size="22" font-weight="500">{title}</text>
  <text x="28" y="63" fill="#BBD5E5" font-size="{PROJECT_METADATA_SIZE}" font-weight="400">{escape(freshness)}</text>
{display_summary}  <path d="M28 75h624" fill="none" stroke="#81CFE6" stroke-opacity=".24"/>
  <path d="M28 75h33" fill="none" stroke="#73E3F8" stroke-opacity=".86" stroke-width="2" stroke-linecap="round"/>
{chr(10).join(metrics)}
{chr(10).join(rows)}
</svg>
'''


def activity_row(event, y, index):
    is_commit = event["kind"] == "commit"
    color = "#8CE9F9" if is_commit else "#8CDEB1"
    # Reserve separate columns for the event type, repository and UTC time.
    # Wrapping keeps a repository's full identity readable even at the
    # maximum supported name length.
    # Keep the existing line allocation so all timeline geometry is preserved.
    name = wrap_project_text(event["repository"], 278, 14)
    message = (event["message"] if event["message"].strip() else "Empty commit message") if is_commit else f"Stable release {event['tag']}"
    lines = wrap_project_text(message, 498, PROJECT_DESCRIPTION_SIZE)
    if len(lines) > 2:
        # Preserve the full event in the accessible description and direct
        # README link while bounding the visual summary to two lines.
        summary = lines[1].rstrip()
        while sum(map(project_character_width, summary + "…")) * PROJECT_DESCRIPTION_SIZE > 498:
            summary = summary[:-1].rstrip()
        lines = [lines[0], summary + "…"]
    timestamp = utc_date(event["timestamp"], "Activity timestamp")
    timestamp_label = "Committer" if is_commit else "Published"
    name_step = 21
    message_step = 18
    name_y = y + 18
    message_y = name_y + (len(name) - 1) * name_step + 20
    node_y = y + 12
    node = (f'<circle cx="48" cy="{node_y}" r="5" fill="#0C1928" stroke="{color}" stroke-width="1.5"/>'
            if is_commit else f'<path d="M48 {node_y - 6}L54 {node_y}L48 {node_y + 6}L42 {node_y}Z" '
                              f'fill="#0C1928" stroke="{color}" stroke-width="1.5" stroke-linejoin="round"/>')
    content = [
        f'    <g id="activity-node-{index}" aria-hidden="true">{node}'
        f'<circle cx="48" cy="{node_y}" r="1.8" fill="{color}"/></g>',
        project_text(["Commit" if is_commit else "Release"], 72, name_y, FULL_WIDTH_BODY_SIZE, color, 600, step=18),
        f'    <text x="636" y="{name_y}" text-anchor="end" font-size="{FULL_WIDTH_METADATA_SIZE}" font-weight="400"'
        f' fill="#BBD5E5">{timestamp_label} {timestamp:%Y-%m-%d %H:%M:%S} UTC</text>',
        project_text(name, 138, name_y, FULL_WIDTH_BODY_SIZE, "#F5F9FF", 400, step=name_step),
        project_text(lines, 138, message_y, FULL_WIDTH_BODY_SIZE, "#BBD5E5", 400, step=message_step),
    ]
    bottom = message_y + (len(lines) - 1) * message_step
    if is_commit:
        content.append(project_text([f"Author {event['author_login']} · SHA {event['sha'][:12]}"],
                                    138, bottom + 18, FULL_WIDTH_METADATA_SIZE, "#BBD5E5", 400, step=16))
        bottom += 18
    height = bottom - y + 14
    return f'''  <g id="activity-row-{index}">
{chr(10).join(content)}
  </g>''', height


def activity_timeline(geometry, events):
    """One restrained read-through of historical records, with arrival pulses."""
    if not events:
        return "", ""
    positions = [y + 12 for y, _ in geometry]
    visits = [.8]
    for left, right in zip(positions, positions[1:]):
        visits.append(round(visits[-1] + .55 + (right - left) / 38, 6))
    cycle = round(max(4, visits[-1] + 2), 6)
    timing = f'dur="{cycle:g}s" begin="0s" repeatCount="indefinite"'

    def key_times(values):
        return ";".join(f"{time / cycle:.9f}".rstrip("0").rstrip(".") for time in values)

    rail = ""
    motion = ['  <g id="activity-timeline-motion" class="motion" aria-hidden="true">']
    if len(positions) > 1:
        distance = positions[-1] - positions[0]
        route = f"M48 {positions[0]}L48 {positions[-1]}"
        rail = f'  <path id="activity-timeline-rail" d="{route}" fill="none" stroke="#365E72" stroke-width="1.2"/>'
        schedule = [0, visits[0] + .55]
        progress = [0, 0]
        for index in range(1, len(positions)):
            fraction = (positions[index] - positions[0]) / distance
            schedule.append(visits[index])
            progress.append(fraction)
            if index < len(positions) - 1:
                schedule.append(visits[index] + .55)
                progress.append(fraction)
        schedule.append(cycle)
        progress.append(1)
        points = ";".join(f"{value:.9f}".rstrip("0").rstrip(".") for value in progress)
        motion.append(f'''    <g id="activity-timeline-signal" opacity="0">
      <animateMotion path="{route}" calcMode="linear" keyPoints="{points}" keyTimes="{key_times(schedule)}" {timing}/>
      <animate attributeName="opacity" values="0;0;.75;.75;0;0"
               keyTimes="{key_times([0, .45, visits[0], visits[-1], visits[-1] + .22, cycle])}" {timing}/>
      <circle r="5" fill="url(#profile-signal-glow)"/>
      <circle r="1.6" fill="#8DF9FF"/>
    </g>''')
    for index, (event, position, arrival) in enumerate(zip(events, positions, visits), 1):
        color = "#8CE9F9" if event["kind"] == "commit" else "#8CDEB1"
        if event["kind"] == "commit":
            glow = f'''      <circle r="8" fill="{color}" fill-opacity=".09"/>
      <circle r="7" fill="none" stroke="{color}" stroke-width="1" stroke-opacity=".7"/>'''
        else:
            # Match the circle's two-unit contour offset and three-unit fill offset
            # perpendicular to the diamond edges: 6 + offset * sqrt(2).
            glow = f'''      <path d="M0 -10.24L10.24 0L0 10.24L-10.24 0Z" fill="{color}" fill-opacity=".09"/>
      <path d="M0 -8.83L8.83 0L0 8.83L-8.83 0Z" fill="none" stroke="{color}" stroke-width="1" stroke-opacity=".7" stroke-linejoin="round"/>'''
        motion.append(f'''    <g id="activity-timeline-pulse-{index}" transform="translate(48 {position})" opacity="0">
      <animate attributeName="opacity" values="0;0;.8;.8;0;0"
               keyTimes="{key_times([0, arrival, arrival + .12, arrival + .45, arrival + .85, cycle])}" {timing}/>
{glow}
      <circle r="2" fill="{color}"/>
    </g>''')
    motion.append("  </g>")
    return rail, "\n".join(motion)


def activity_circuit_texture(height, rows):
    w = ACTIVITY_WIDTH
    traces = [
        ((-1, 15), (16, 15), (23, 8), (112, 8)),
        ((w + 1, 12), (w - 37, 12), (w - 45, 20), (w - 71, 20)),
        ((w + 1, 22), (w - 15, 22), (w - 27, 34), (w - 50, 34)),
        ((-1, height - 13), (18, height - 13), (23, height - 8), (132, height - 8)),
        ((w + 1, height - 13), (w - 18, height - 13), (w - 23, height - 8), (w - 132, height - 8)),
    ]
    for index, (y, row_height) in enumerate(rows):
        if index % 2 == 0:
            traces.append(((-1, y + 12), (9, y + 12), (18, y + 21), (18, y + row_height - 16)))
        else:
            traces.append(((w + 1, y + 12), (w - 9, y + 12), (w - 18, y + 21),
                           (w - 18, y + row_height - 16)))
    clearance = f'''    <mask id="profile-activity-clearance" maskUnits="userSpaceOnUse" maskContentUnits="userSpaceOnUse"
          x="0" y="0" width="{w}" height="{height}" style="mask-type: luminance">
      <rect width="{w}" height="{height}" fill="white"/>
      <rect x="24" y="18" width="566" height="60" fill="black"/>
      <rect x="24" y="86" width="632" height="{height - 104}" fill="black"/>
    </mask>'''
    return (texture_defs(w, height, 18, clearance=clearance),
            render_circuit_texture(w, height, traces, traces, phase=3, mask="profile-activity-clearance"))


def development_activity_card(snapshot):
    events = validated_activity(snapshot)
    selected = displayed_activity(events or [])
    title = "Live Development Activity"
    if events is None:
        freshness = "Development activity unavailable"
        description = "Waiting for a complete development activity observation."
    else:
        observed = utc_date(snapshot["development_activity"]["observed_at"], "Activity observation")
        freshness = f"Collected {observed:%Y-%m-%d %H:%M} UTC · Recent verified commits and releases"
        description = f"{len(selected)} recent events from a bounded history of qualifying public code projects. {freshness}."
        description += " Timeline motion highlights historical records. "
        for event in selected:
            detail = (f"{event['message'] or 'Empty commit message'}. Author {event['author_login']}, SHA {event['sha'][:12]}"
                      if event["kind"] == "commit" else f"Stable release {event['tag']}")
            description += f"{event['repository']}. {event['kind'].capitalize()}. {event['timestamp']}. {detail}. "
    rows, geometry = [], []
    y = 90
    for index, event in enumerate(selected, 1):
        row, row_height = activity_row(event, y, index)
        rows.append(row)
        geometry.append((y, row_height))
        if index < len(selected):
            separator = y + row_height + 4
            rows.append(f'  <path d="M72 {separator}H636" fill="none" stroke="#2D4B5D" stroke-opacity=".75"/>')
        y += row_height + 8
    if not rows:
        message = ("Waiting for a complete development activity observation." if events is None
                   else "No qualifying activity observed in the scanned history.")
        rows.append(f'''  <rect x="28" y="{y}" width="624" height="76" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="340" y="{y + 43}" text-anchor="middle" font-size="{FULL_WIDTH_BODY_SIZE}" font-weight="400" fill="#BBD5E5">{message}</text>''')
        geometry.append((y, 76))
        y += 88
    height = y + 12
    rail, timeline_motion = activity_timeline(geometry, selected)
    panel = (f'  <rect x="28" y="86" width="624" height="{height - 104}" rx="12" '
             'fill="#0C1928" fill-opacity=".7" stroke="#2D4B5D"/>' if selected else "")
    defs, texture = activity_circuit_texture(height, geometry)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{ACTIVITY_WIDTH}" height="{height}"
     viewBox="0 0 {ACTIVITY_WIDTH} {height}" role="img" aria-labelledby="activity-title activity-description">
  <title id="activity-title">{title}</title>
  <desc id="activity-description">{escape(description)}</desc>
  <style>
    text {{ font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; }}
    @media (prefers-reduced-motion: reduce) {{ .motion {{ display: none; }} }}
  </style>
  <defs>
    <linearGradient id="activity-background" x2="1" y2="1">
      <stop stop-color="#122D42"/>
      <stop offset=".46" stop-color="#0B1C2C"/>
      <stop offset="1" stop-color="#080F1D"/>
    </linearGradient>
    <linearGradient id="activity-edge" x2="1" y2="1">
      <stop stop-color="#6198B1"/>
      <stop offset=".5" stop-color="#28485B"/>
      <stop offset="1" stop-color="#365E72"/>
    </linearGradient>
    <radialGradient id="activity-halo" cx=".23" cy=".4" r=".7">
      <stop stop-color="#43BBD7" stop-opacity=".16"/>
      <stop offset="1" stop-color="#43BBD7" stop-opacity="0"/>
    </radialGradient>
{defs}
  </defs>
  <rect x="1" y="1" width="678" height="{height - 2}" rx="18" fill="url(#activity-background)"/>
  <rect x="1" y="1" width="678" height="{height - 2}" rx="18" fill="url(#activity-halo)"/>
{texture}
  <rect x="1" y="1" width="678" height="{height - 2}" rx="18" fill="none" stroke="url(#activity-edge)" stroke-width="1.5"/>
  <path d="M25 3h630" fill="none" stroke="#D3F8FF" stroke-opacity=".14" stroke-linecap="round"/>
  <text x="28" y="41" fill="#F5F9FF" font-size="{FULL_WIDTH_HEADING_SIZE}" font-weight="500">{title}</text>
  <text x="28" y="63" fill="#BBD5E5" font-size="{FULL_WIDTH_METADATA_SIZE}" font-weight="400">{escape(freshness)}</text>
  <path d="M28 75h624" fill="none" stroke="#81CFE6" stroke-opacity=".24"/>
  <path d="M28 75h33" fill="none" stroke="#73E3F8" stroke-opacity=".86" stroke-width="2" stroke-linecap="round"/>
{panel}
{rail}
{chr(10).join(rows)}
{timeline_motion}
</svg>
'''


class CardTreeBuilder(ET.TreeBuilder):
    def pi(self, target, text):
        raise ValueError("Generated card contains an XML processing instruction.")

    def doctype(self, name, pubid, system):
        raise ValueError("Generated card contains an XML document type declaration.")


def parse_card(source):
    return ET.fromstring(source, parser=ET.XMLParser(target=CardTreeBuilder()))


def validate_svg(source, *, size=(WIDTH, HEIGHT)):
    root = parse_card(source)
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
            not node.tag.startswith(SVG)
            or node.tag in {SVG + "script", SVG + "foreignObject", SVG + "image"}
            or attribute_names & {"href", "src", "base"}
            or any(name.startswith("on") for name in attribute_names)
        ):
            raise ValueError("Generated card contains unsupported SVG content.")
        values = list(node.attrib.values())
        if node.tag == SVG + "style":
            values.append(node.text or "")
        for value in values:
            if re.search(r"@import\b", value, re.IGNORECASE) or "\\" in value or "/*" in value:
                raise ValueError("Generated card contains an external stylesheet.")
            for url in re.findall(r"url\s*\(([^)]*)\)", value, re.IGNORECASE):
                if not re.fullmatch(r"#[\w-]+", url):
                    raise ValueError("Generated card contains an external SVG reference.")
                refs.add(url[1:])
    if len(set(ids)) != len(ids) or not refs or not refs <= set(ids):
        raise ValueError("Generated card has invalid internal SVG references.")


def validate_dashboard_svg(source):
    validate_variable_height_svg(source, DASHBOARD_WIDTH)


def validate_activity_svg(source):
    validate_variable_height_svg(source, ACTIVITY_WIDTH)


def validate_variable_height_svg(source, width):
    root = parse_card(source)
    height = root.get("height", "")
    if not re.fullmatch(r"[1-9][0-9]*", height):
        raise ValueError("Invalid card height.")
    validate_svg(source, size=(width, int(height)))


def unified_artifacts(snapshot, readme_path):
    # Import lazily because the unified renderer shares this module's SVG
    # primitives and is also usable as a standalone preview CLI.
    if __package__:
        from .render_unified_dashboard import unified_dashboard_card, validate_unified_svg
    else:
        from render_unified_dashboard import unified_dashboard_card, validate_unified_svg
    projects = validated_projects(snapshot)
    if projects is None:
        raise ValueError("Unified dashboard publication requires a complete project inventory.")
    engineering, inventory = publication_engineering(snapshot, projects)
    previous = read_history(readme_path.parent / "assets" / HISTORY_FILE)
    if previous["records"] and inventory is None and (engineering is None or engineering["items"] is None):
        raise ValueError("Historical engineering identities cannot be reconciled with this collection.")
    source = unified_dashboard_card(snapshot, history=previous)
    validate_unified_svg(source)
    history = updated_history(snapshot, previous, projects=projects, engineering=engineering)
    return source, history_bytes(history)


def validate_unified_publication(cards_dir, readme_path, snapshot, projects, events):
    """Validate the single dashboard, historical evidence and linked README atomically."""
    dashboard = cards_dir / DASHBOARD_CARD
    history = cards_dir / HISTORY_FILE
    activity = cards_dir / ACTIVITY_CARD
    readme = cards_dir / "README.md"
    if snapshot["unified_publication"] not in ("rendered", "retained"):
        raise ValueError("Invalid unified publication state.")
    expected_readme = readme_path.read_bytes()
    if snapshot["unified_publication"] == "rendered":
        expected, expected_history = unified_artifacts(snapshot, readme_path)
        if __package__:
            from .render_unified_dashboard import validate_unified_svg
        else:
            from render_unified_dashboard import validate_unified_svg
        source = dashboard.read_bytes()
        validate_unified_svg(source)
        if source != expected.encode("utf-8") or history.read_bytes() != expected_history:
            raise ValueError("Unified dashboard or engineering evidence artifact does not match the collected observation.")
        expected_readme = replace_project_links(expected_readme, projects, login=snapshot["github_login"])
    elif dashboard.exists() or history.exists():
        raise ValueError("Unexpected project artifacts for a retained unified dashboard.")
    if events is not None:
        source = activity.read_bytes()
        validate_activity_svg(source)
        if source != development_activity_card(snapshot).encode("utf-8"):
            raise ValueError("Activity artifact does not match the collected observation.")
        expected_readme = replace_activity_links(expected_readme, events)
    elif activity.exists():
        raise ValueError("Unexpected activity artifact without a complete observation.")
    if dashboard.exists() or activity.exists():
        if readme.read_bytes() != expected_readme:
            raise ValueError("README artifact does not match the permitted generated block update.")
    elif readme.exists():
        raise ValueError("Unexpected README artifact without a replacement card.")


def validate_project_publication(cards_dir, readme_path, *, snapshot=None):
    """Validate complete optional cards and the exact generated README updates."""
    if snapshot is None:
        snapshot = read_snapshot(cards_dir / "profile-stats.json")
    projects = validated_projects(snapshot)
    events = validated_activity(snapshot)
    if "unified_publication" in snapshot:
        validate_unified_publication(cards_dir, readme_path, snapshot, projects, events)
        return
    if (cards_dir / HISTORY_FILE).exists():
        raise ValueError("Unexpected engineering history in a legacy publication.")
    dashboard = cards_dir / DASHBOARD_CARD
    activity = cards_dir / ACTIVITY_CARD
    readme = cards_dir / "README.md"
    if projects is None:
        if dashboard.exists() or activity.exists() or readme.exists():
            raise ValueError("Unexpected project artifacts without a complete inventory.")
        return
    source = dashboard.read_bytes()
    validate_dashboard_svg(source)
    if source != project_dashboard_card(snapshot).encode("utf-8"):
        raise ValueError("Dashboard artifact does not match the collected inventory.")
    expected_readme = replace_project_links(readme_path.read_bytes(), projects, login=snapshot["github_login"])
    if events is not None:
        activity_source = activity.read_bytes()
        validate_activity_svg(activity_source)
        if activity_source != development_activity_card(snapshot).encode("utf-8"):
            raise ValueError("Activity artifact does not match the collected observation.")
        expected_readme = replace_activity_links(expected_readme, events)
    elif activity.exists():
        raise ValueError("Unexpected activity artifact without a complete observation.")
    if readme.read_bytes() != expected_readme:
        raise ValueError("README artifact does not match the permitted generated block update.")


class OptionalPublicationError(ValueError):
    """The base bundle is valid, but the optional unified/linked artifacts failed validation."""


def validate_publication(cards_dir, readme_path):
    """Verify every published SVG against the same minimized snapshot."""
    allowed = {*CARD_NAMES, TRAFFIC_CARD, DASHBOARD_CARD, ACTIVITY_CARD, HISTORY_FILE, "README.md", "profile-stats.json"}
    if any(path.name not in allowed or not path.is_file() or path.is_symlink() for path in cards_dir.iterdir()):
        raise ValueError("Unexpected file in the publication bundle.")
    snapshot = read_snapshot(cards_dir / "profile-stats.json")
    if snapshot != publication_snapshot(snapshot):
        raise ValueError("Publication snapshot contains noncanonical or unnecessary data.")
    if ("engineering" in snapshot or "engineering_inventory" in snapshot) and "unified_publication" not in snapshot:
        raise ValueError("Engineering publication requires a unified dashboard decision.")
    for name, render, size in (
        (CARD_NAMES[0], github_card, (WIDTH, HEIGHT)),
        (CARD_NAMES[1], languages_card, (WIDTH, HEIGHT)),
        (TRAFFIC_CARD, repository_traffic_card, TRAFFIC_SIZE),
    ):
        source = (cards_dir / name).read_bytes()
        validate_svg(source, size=size)
        if source != render(snapshot).encode("utf-8"):
            raise ValueError(f"{name} artifact does not match the collected snapshot.")
    try:
        validate_project_publication(cards_dir, readme_path, snapshot=snapshot)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ET.ParseError) as error:
        if "unified_publication" in snapshot:
            raise OptionalPublicationError("Optional publication artifacts do not match the validated observation.") from error
        raise


def write_cards(cards, output_dir, *, readme=None, history=None):
    if not cards:
        return
    for name, source in cards.items():
        if name == DASHBOARD_CARD:
            validate_dashboard_svg(source)
            if parse_card(source).get("aria-labelledby") == "unified-title unified-description":
                if __package__:
                    from .render_unified_dashboard import validate_unified_svg
                else:
                    from render_unified_dashboard import validate_unified_svg
                validate_unified_svg(source)
        elif name == ACTIVITY_CARD:
            validate_activity_svg(source)
        else:
            validate_svg(source, size=TRAFFIC_SIZE if name == TRAFFIC_CARD else (WIDTH, HEIGHT))
    artifacts = {name: source.encode("utf-8") for name, source in cards.items()}
    if readme is not None:
        if DASHBOARD_CARD not in cards and ACTIVITY_CARD not in cards:
            raise ValueError("Generated README requires a matching dashboard or activity card.")
        artifacts["README.md"] = readme
    if history is not None:
        if DASHBOARD_CARD not in cards or readme is None:
            raise ValueError("Engineering history requires a matching dashboard and generated links.")
        artifacts[HISTORY_FILE] = history
    output_dir.mkdir(parents=True, exist_ok=True)
    # Windows replacements keep the staged file's ACL. Stage beside the final
    # cards so they inherit the output directory's permissions.
    prefix = f".profile-cards-{uuid4().hex}-"
    with ExitStack() as cleanup, ExitStack() as backup_cleanup:
        staged = {}
        backups = {}
        for name, source in artifacts.items():
            target = output_dir / name
            staged[name] = output_dir / f"{prefix}{name}"
            with staged[name].open("xb") as file:
                cleanup.callback(staged[name].unlink, missing_ok=True)
                file.write(source)
            if target.exists():
                backup = output_dir / f"{prefix}{name}.previous"
                with backup.open("xb") as file:
                    backup_cleanup.callback(backup.unlink, missing_ok=True)
                    file.write(target.read_bytes())
                backups[name] = backup

        published = []
        try:
            for name in artifacts:
                os.replace(staged[name], output_dir / name)
                published.append(name)
        except OSError as publication_error:
            failed = []
            for name in reversed(published):
                try:
                    if name in backups:
                        os.replace(backups[name], output_dir / name)
                    else:
                        (output_dir / name).unlink()
                except OSError:
                    failed.append(name)
            if failed:
                backup_cleanup.pop_all()
                raise OSError(f"Rollback failed for {', '.join(failed)}. Recovery backups retained in "
                              f"{output_dir} with prefix {prefix}.") from publication_error
            raise


def write_publication_bundle(cards, snapshot, output_dir, readme_path, *, readme, history):
    """Expose only a fully validated, fresh publication directory."""
    if output_dir.is_symlink() or (output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir()))):
        raise ValueError("Publication requires a fresh, empty output directory.")
    if (ROOT / "assets").resolve() in (output_dir.resolve(), *output_dir.resolve().parents):
        raise ValueError("Publication bundles must be staged outside deployed assets.")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".profile-cards-publication-", dir=output_dir.parent) as temporary:
        staged = Path(temporary) / "bundle"
        optional_failure = False
        try:
            write_cards(cards, staged, readme=readme, history=history)
        except (ValueError, TypeError, KeyError, RuntimeError, ET.ParseError):
            if "unified_publication" not in snapshot or not ({DASHBOARD_CARD, ACTIVITY_CARD} & cards.keys()):
                raise
            optional_failure = True
        else:
            write_snapshot(staged / "profile-stats.json", snapshot)
            try:
                validate_publication(staged, readme_path)
            except OptionalPublicationError:
                optional_failure = True
        if optional_failure:
            print("Optional bundle validation failed. Preserving previous optional assets.", file=sys.stderr)
            snapshot = snapshot | {"unified_publication": "retained"}
            if "development_activity" in snapshot:
                snapshot["development_activity"] = {"schema_version": 1, "status": "unavailable"}
            staged = Path(temporary) / "base"
            base_cards = {name: cards[name] for name in (*CARD_NAMES, TRAFFIC_CARD)}
            write_cards(base_cards, staged)
            write_snapshot(staged / "profile-stats.json", snapshot)
            validate_publication(staged, readme_path)
            cards = base_cards
        if output_dir.exists():
            output_dir.rmdir()  # Only an empty destination may be replaced.
        os.rename(staged, output_dir)
    return tuple(cards)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input", type=Path, help="Verified profile-stats.json snapshot")
    mode.add_argument("--initialize", action="store_true", help="Create missing unavailable cards")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "assets", help="Target directory")
    parser.add_argument("--readme", type=Path, help="Source README for a generated candidate in the target directory")
    parser.add_argument("--publication", action="store_true", help="Write a minimized snapshot and verify publication artifacts")
    args = parser.parse_args()
    if args.publication and (args.initialize or args.readme is None):
        parser.error("--publication requires --input and --readme.")
    try:
        if args.publication and any(part.casefold() == "preview" or part.casefold().startswith("preview-")
                                    for part in args.input.resolve().parts[:-1]):
            raise ValueError("Preview inputs are excluded from publication.")
        snapshot = None if args.initialize else read_snapshot(args.input, isolate_optional=args.publication)
        synthetic = snapshot is not None and "synthetic_preview" in snapshot
        if synthetic and not args.publication:
            relative = args.output_dir.resolve().relative_to(ROOT.resolve())
            if not relative.parts or not (relative.parts[0] == "preview" or relative.parts[0].startswith("preview-")):
                raise ValueError("Synthetic inputs must render in an ignored preview directory.")
        if args.publication:
            snapshot = publication_snapshot(snapshot)
        cards = dict(zip(CARD_NAMES, (github_card(snapshot), languages_card(snapshot))))
        cards[TRAFFIC_CARD] = repository_traffic_card(snapshot)
        projects = validated_projects(snapshot)
        events = validated_activity(snapshot)
        readme = None
        history = None
        integrated = snapshot is not None and ("engineering" in snapshot or "engineering_inventory" in snapshot
                     or (args.publication and (args.readme.parent / "assets" / HISTORY_FILE).exists()))
        if integrated and args.publication:
            snapshot["unified_publication"] = "retained"
            if projects is not None and "engineering" in snapshot:
                try:
                    source, candidate_history = unified_artifacts(snapshot, args.readme)
                    candidate_readme = replace_project_links(args.readme.read_bytes(), projects, login=snapshot["github_login"])
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, ET.ParseError):
                    print("Unified dashboard unavailable. Preserving the previous dashboard, evidence and project links.", file=sys.stderr)
                else:
                    cards[DASHBOARD_CARD] = source
                    readme, history = candidate_readme, candidate_history
                    snapshot["unified_publication"] = "rendered"
        elif integrated and projects is not None:
            if __package__:
                from .render_unified_dashboard import unified_dashboard_card
            else:
                from render_unified_dashboard import unified_dashboard_card
            cards[DASHBOARD_CARD] = unified_dashboard_card(snapshot, synthetic_preview=synthetic)
            if args.readme is not None:
                readme = replace_project_links(args.readme.read_bytes(), projects, login=snapshot["github_login"])
        elif projects is not None or args.initialize:
            cards[DASHBOARD_CARD] = project_dashboard_card(snapshot)
            if projects is not None and args.readme is not None:
                readme = replace_project_links(args.readme.read_bytes(), projects, login=snapshot["github_login"])
        if events is not None or args.initialize:
            try:
                activity_source = development_activity_card(snapshot)
                activity_readme = readme
                if events is not None and args.readme is not None:
                    activity_readme = replace_activity_links(readme if readme is not None else args.readme.read_bytes(), events)
                validate_activity_svg(activity_source)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, ET.ParseError):
                if not (integrated and args.publication):
                    raise
                snapshot["development_activity"] = {"schema_version": 1, "status": "unavailable"}
                print("Development activity unavailable. Preserving previous activity and links.", file=sys.stderr)
            else:
                cards[ACTIVITY_CARD] = activity_source
                readme = activity_readme
        if args.initialize:
            cards = {name: source for name, source in cards.items() if not (args.output_dir / name).exists()}
        if args.publication:
            written = write_publication_bundle(cards, snapshot, args.output_dir, args.readme, readme=readme, history=history)
        else:
            write_cards(cards, args.output_dir, readme=readme, history=history)
            written = tuple(cards)
    except (OSError, ValueError, ET.ParseError) as error:
        print(f"Profile statistics rendering failed: {error}", file=sys.stderr)
        return 1
    if written:
        print(f"Wrote {', '.join(written)} in {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

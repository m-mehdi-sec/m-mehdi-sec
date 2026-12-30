"""Render a self-contained Security Engineering dashboard for local preview.

Engineering evidence and CI observations are validated independently of the
other optional cards. Preview generation never writes the publication bundle.
"""

import argparse
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape

if __package__:
    from .profile_engineering import VERIFIED_TEST_WORKFLOWS, validated_engineering
    from .profile_json import read_json_file
    from .render_profile_stats import (DASHBOARD_WIDTH, ROOT, SVG, dashboard_circuit_texture, parse_card,
                                       project_text, validate_variable_height_svg, wrap_project_text)
else:
    from profile_engineering import VERIFIED_TEST_WORKFLOWS, validated_engineering
    from profile_json import read_json_file
    from render_profile_stats import (DASHBOARD_WIDTH, ROOT, SVG, dashboard_circuit_texture, parse_card,
                                      project_text, validate_variable_height_svg, wrap_project_text)


ENGINEERING_CARD = "security-engineering-dashboard.svg"
ENGINEERING_WIDTH = DASHBOARD_WIDTH
PREVIEW_DIR = ROOT / "preview-engineering"
TITLE = "Security Engineering"
SUBTITLE = "Source-reviewed projects and CI evidence"
STYLE = '''
    text { font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; }
    @media (prefers-reduced-motion: reduce) { .motion { display: none; } }
  '''

PRIMARY = "#F5F9FF"
SECONDARY = "#BBD5E5"
ACCENT = "#8CE9F9"
SUCCESS = "#8CDEB1"
FAILURE = "#EB9CBC"
CAUTION = "#E0BC66"

METRICS = (
    ("Verified security code projects", "Source review"),
    ("Projects with automated test suites", "Source review"),
    ("Projects with verified CI", "GitHub Actions"),
    ("Projects with live integrations", "Documentation"),
)
CONCLUSIONS = {
    "success": ("Success", SUCCESS),
    "failure": ("Failure", FAILURE),
    "cancelled": ("Cancelled", CAUTION),
    "skipped": ("Skipped", SECONDARY),
    "timed_out": ("Timed out", CAUTION),
    "neutral": ("Neutral", SECONDARY),
    "action_required": ("Action required", CAUTION),
    "stale": ("Stale", CAUTION),
    "startup_failure": ("Startup failure", FAILURE),
}
WORKFLOW_LABELS = {
    "active": "Workflow active",
    "deleted": "Workflow deleted",
    "disabled_fork": "Disabled · fork",
    "disabled_inactivity": "Disabled · inactivity",
    "disabled_manually": "Disabled · manual",
}
FAILURE_LABELS = {
    "access_denied": "Access denied",
    "not_found": "Resource unavailable",
    "rate_limited": "Rate limited",
    "deadline_exceeded": "Collection deadline",
    "request_failed": "Request failed",
    "invalid_metadata": "Invalid metadata",
    "history_limit": "History search limit",
}


def security_classified(item):
    return item["curated"].get("security_project", {}).get("status") == "verified"


def metric_totals(items):
    """Return confirmed counts and uncertainty over the qualifying inventory.

    Every metric concerns source-verified security projects. Unreviewed code
    projects and unresolved evidence contribute to uncertainty, never to the
    confirmed count or a fabricated negative observation.
    """
    if items is None:
        return [(None, None)] * len(METRICS)
    verified = [item for item in items if security_classified(item)]
    unreviewed = len(items) - len(verified)
    totals = [(len(verified), unreviewed)]
    observations = (
        ([item["curated"]["test_suite"]["status"] for item in verified], "present", "absent"),
        ([item["ci"]["status"] for item in verified], "present", "absent"),
        ([item["curated"]["live_integration"]["status"] for item in verified], "documented", "not_documented"),
    )
    for states, positive, negative in observations:
        totals.append((states.count(positive), unreviewed + sum(state not in {positive, negative} for state in states)))
    return totals


def metric_display(confirmed, unknown, provenance):
    if confirmed is None:
        return "—", "Unavailable"
    value = f"{confirmed:,}" if confirmed or not unknown else "—"
    detail = f"{provenance} · {unknown:,} unknown" if unknown else provenance
    return value, detail


def metric_tile(x, y, label, value, detail):
    return f'''  <g>
    <rect x="{x}" y="{y}" width="306" height="72" rx="10" fill="#0C1928" stroke="#2D4B5D"/>
    <text x="{x + 16}" y="{y + 22}" fill="{SECONDARY}" font-size="15" font-weight="400">{escape(label)}</text>
    <text x="{x + 16}" y="{y + 55}" fill="{PRIMARY}" font-size="28" font-weight="500">{escape(value)}</text>
    <text x="{x + 290}" y="{y + 54}" text-anchor="end" fill="{SECONDARY}" font-size="12" font-weight="400">{escape(detail)}</text>
  </g>'''


def ci_row(item, y, *, framed=True):
    ci = item["ci"]
    workflow = ci["workflow"]
    # A curated workflow identity can be displayed when an API observation
    # failed, but its state and run conclusion must remain unavailable.
    workflow_name = ("Unverified test workflow" if ci["status"] == "unverified"
                     else (workflow or VERIFIED_TEST_WORKFLOWS[item["name"]])["name"])
    if workflow is None:
        state = "Curated workflow identity"
        status, color = {"absent": ("Workflow absent", SECONDARY), "unverified": ("CI unverified", SECONDARY),
                         "unavailable": ("Workflow unavailable", CAUTION)}[ci["status"]]
        detail = [FAILURE_LABELS[ci["failure_reason"]]] if ci["failure_reason"] else []
    else:
        state = WORKFLOW_LABELS[workflow["state"]]
        observation = ci["latest_completed_run"]
        if observation["status"] == "observed":
            run = observation["run"]
            status, color = CONCLUSIONS[run["conclusion"]]
            if run["run_started_at"] is None:
                detail = ["Execution date unknown", f"Updated {run['updated_at'][:10]} UTC"]
            else:
                detail = [f"Run {run['run_started_at'][:10]} UTC"]
        elif observation["status"] == "none":
            status, color, detail = "No completed run", SECONDARY, []
        elif observation["status"] == "unavailable":
            status, color, detail = "Run unavailable", CAUTION, [FAILURE_LABELS[observation["failure_reason"]]]
        else:
            status, color, detail = "Run unverified", SECONDARY, []

    name_lines = wrap_project_text(item["name"], 368, 18)
    workflow_lines = wrap_project_text(workflow_name, 368, 15)
    name_y = y + 24
    workflow_y = name_y + (len(name_lines) - 1) * 22 + 20
    state_y = workflow_y + (len(workflow_lines) - 1) * 19 + 19
    left = [project_text(name_lines, 44, name_y, 17, PRIMARY, 500, step=22),
            project_text(workflow_lines, 44, workflow_y, 14, SECONDARY, 400, step=19),
            project_text([state], 44, state_y, 12, ACCENT if workflow and workflow["state"] == "active" else SECONDARY,
                         400, step=17)]
    if not security_classified(item):
        state_y += 17
        left.append(project_text(["Security project unverified"], 44, state_y, 11, SECONDARY, 400, step=17))

    status_lines = wrap_project_text(status, 176, 16)
    detail_lines = [line for value in detail for line in wrap_project_text(value, 176, 13)]
    status_y = y + 25
    detail_y = status_y + (len(status_lines) - 1) * 20 + 22
    right = [f'    <circle cx="448" cy="{status_y - 5}" r="3" fill="{color}"/>',
             project_text(status_lines, 460, status_y, 16, color, 500, step=20),
             project_text(detail_lines, 460, detail_y, 13, SECONDARY, 400, step=17)]
    right_bottom = detail_y + (len(detail_lines) - 1) * 17 if detail_lines else status_y + (len(status_lines) - 1) * 20
    height = max(80, state_y - y + 16, right_bottom - y + 16)
    summary = ", ".join([item["name"], workflow_name, state, status, *detail])
    frame = f'    <rect x="28" y="{y}" width="624" height="{height}" rx="12" fill="#0C1928" stroke="#2D4B5D"/>\n' if framed else ""
    return f'''  <g>
{frame}{chr(10).join(left)}
    <path d="M426 {y + 14}V{y + height - 14}" fill="none" stroke="#2D4B5D" stroke-opacity=".72"/>
{chr(10).join(right)}
  </g>''', height, summary


def engineering_dashboard_card(snapshot, *, synthetic_preview=False):
    synthetic_preview = synthetic_preview or (isinstance(snapshot, dict) and snapshot.get("synthetic_preview") is True)
    """Render validated engineering evidence, including explicit unavailable data."""
    observation = validated_engineering(snapshot)
    items = observation["items"] if observation is not None else None
    status = observation["status"] if observation is not None else "unavailable"
    subtitle = "Synthetic preview · Engineering evidence" if synthetic_preview else SUBTITLE
    if observation is None:
        freshness = "Collection unavailable"
    else:
        observed = observation["observed_at"]
        time_label = "Attempted" if status == "unavailable" else "Collected"
        freshness = f"{time_label} {observed[:10]} {observed[11:16]} UTC · {status.title()}"

    metric_lines = [metric_display(confirmed, unknown, provenance)
                    for (confirmed, unknown), (_, provenance) in zip(metric_totals(items), METRICS)]
    metrics = [metric_tile(x, y, label, value, detail)
               for (x, y), (label, _), (value, detail) in zip(
                   ((28, 86), (346, 86), (28, 170), (346, 170)), METRICS, metric_lines)]
    description = ". ".join([subtitle, freshness, *(f"{label}: {value} ({detail})"
                             for (label, _), (value, detail) in zip(METRICS, metric_lines))])

    rows, geometry = [], [(170, 72)]
    y = 282
    workflows = sorted((item for item in items or [] if item["name"] in VERIFIED_TEST_WORKFLOWS),
                       key=lambda item: (item["name"].casefold(), item["name"]))
    for item in workflows:
        row, row_height, summary = ci_row(item, y)
        rows.append(row)
        geometry.append((y, row_height))
        description += ". " + summary
        y += row_height + 12
    if not rows:
        message = "Engineering CI data unavailable." if items is None else (
            "No qualifying code projects." if not items else "No source-verified test workflows in this inventory.")
        description += ". " + message
        rows.append(f'''  <rect x="28" y="{y}" width="624" height="80" rx="12" fill="#0C1928" stroke="#2D4B5D"/>
  <text x="340" y="{y + 45}" text-anchor="middle" font-size="14" font-weight="400" fill="{SECONDARY}">{escape(message)}</text>''')
        geometry.append((y, 80))
        y += 92
    height = y + 12
    body = f'''{chr(10).join(metrics)}
  <text x="28" y="266" fill="{PRIMARY}" font-size="17" font-weight="500">Continuous integration</text>
  <text x="652" y="266" text-anchor="end" fill="{SECONDARY}" font-size="13" font-weight="400">Latest completed runs</text>
{chr(10).join(rows)}'''
    header_right = (f'  <text x="652" y="63" text-anchor="end" fill="{CAUTION if status != "complete" else SECONDARY}" '
                    f'font-size="12" font-weight="400">{escape(freshness)}</text>\n')
    source = dashboard_frame("engineering", TITLE, description, subtitle, body, height, geometry,
                             synthetic_preview=synthetic_preview, header_right=header_right)
    validate_engineering_svg(source)
    return source


def dashboard_frame(prefix, title, description, subtitle, body, height, geometry, *, synthetic_preview=False,
                    header_right="", extra_defs="", title_size=22, subtitle_size=12):
    """Shared 680-unit dashboard shell with the established circuit texture."""
    defs, texture = dashboard_circuit_texture(height, geometry)
    if extra_defs:
        defs += "\n" + extra_defs
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{ENGINEERING_WIDTH}" height="{height}"
     viewBox="0 0 {ENGINEERING_WIDTH} {height}" role="img" aria-labelledby="{prefix}-title {prefix}-description">
  <title id="{prefix}-title">{escape(title)}</title>
  <desc id="{prefix}-description">{escape(description)}</desc>
  <style>{STYLE}</style>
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
{defs}
  </defs>
  <rect x="1" y="1" width="{ENGINEERING_WIDTH - 2}" height="{height - 2}" rx="18" fill="url(#{prefix}-background)"/>
  <rect x="1" y="1" width="{ENGINEERING_WIDTH - 2}" height="{height - 2}" rx="18" fill="url(#{prefix}-halo)"/>
{texture}
  <rect x="1" y="1" width="{ENGINEERING_WIDTH - 2}" height="{height - 2}" rx="18" fill="none" stroke="url(#{prefix}-edge)" stroke-width="1.5"/>
  <path d="M25 3h630" fill="none" stroke="#D3F8FF" stroke-opacity=".14" stroke-linecap="round"/>
  <text x="28" y="41" fill="{PRIMARY}" font-size="{title_size}" font-weight="500">{escape(title)}</text>
  <text x="28" y="63" fill="{CAUTION if synthetic_preview else SECONDARY}" font-size="{subtitle_size}" font-weight="{500 if synthetic_preview else 400}">{escape(subtitle)}</text>
{header_right}  <path d="M28 75h624" fill="none" stroke="#81CFE6" stroke-opacity=".24"/>
  <path d="M28 75h33" fill="none" stroke="#73E3F8" stroke-opacity=".86" stroke-width="2" stroke-linecap="round"/>
{body}
</svg>
'''


# The existing validator checks the SVG tree, dimensions, references, external
# resources and executable content. Engineering adds a strict vocabulary for
# its own generated elements and the shared circuit animation primitives.
ELEMENT_ATTRIBUTES = {
    "svg": {"width", "height", "viewBox", "role", "aria-labelledby"},
    "title": {"id"}, "desc": {"id"}, "style": set(), "defs": set(),
    "linearGradient": {"id", "x2", "y2"}, "radialGradient": {"id", "cx", "cy", "r"},
    "stop": {"offset", "stop-color", "stop-opacity"},
    "pattern": {"id", "width", "height", "patternUnits"},
    "clipPath": {"id"},
    "mask": {"id", "maskUnits", "maskContentUnits", "x", "y", "width", "height", "style"},
    "rect": {"x", "y", "width", "height", "rx", "fill", "stroke", "stroke-width"},
    "path": {"d", "fill", "stroke", "stroke-opacity", "stroke-width", "stroke-linecap"},
    "circle": {"cx", "cy", "r", "fill", "fill-opacity"},
    "g": {"id", "class", "clip-path", "aria-hidden", "mask", "opacity", "fill", "stroke", "stroke-opacity",
          "stroke-linecap", "fill-opacity", "transform"},
    "text": {"x", "y", "fill", "font-size", "font-weight", "text-anchor"},
    "animateMotion": {"path", "calcMode", "keyPoints", "keyTimes", "dur", "begin", "repeatCount"},
    "animate": {"attributeName", "values", "keyTimes", "dur", "begin", "repeatCount"},
}
NUMBER = r"-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
UNIT_INTERVAL = r"(?:0(?:\.[0-9]+)?|\.[0-9]+|1(?:\.0+)?)"
ROUTE = r"M-?[0-9]+ -?[0-9]+(?:L-?[0-9]+ -?[0-9]+)+"
PATH = rf"(?:{ROUTE}|M{NUMBER} {NUMBER}[HhVv]{NUMBER}|M{NUMBER} 0H0V{NUMBER})"
PAINT = r"(?:#[0-9A-Fa-f]{6}|none|white|black|url\(#[A-Za-z][A-Za-z0-9_-]*\))"
ANIMATION_TAGS = {"animate", "animateMotion"}
ELEMENT_CHILDREN = {
    "svg": {"title", "desc", "style", "defs", "rect", "path", "text", "g"},
    "defs": {"linearGradient", "radialGradient", "pattern", "clipPath", "mask"},
    "linearGradient": {"stop"}, "radialGradient": {"stop"},
    "pattern": {"path", "circle"}, "clipPath": {"rect"}, "mask": {"rect"},
    "g": {"g", "rect", "path", "circle", "text", "animate", "animateMotion"},
}
FIXED_ATTRIBUTES = {
    "class": {"motion"}, "role": {"img"}, "aria-hidden": {"true"}, "text-anchor": {"end", "middle"},
    "font-weight": {"400", "500"}, "patternUnits": {"userSpaceOnUse"}, "maskUnits": {"userSpaceOnUse"},
    "maskContentUnits": {"userSpaceOnUse"}, "stroke-linecap": {"round"},
}


def valid_animation(node, tag):
    if set(node.attrib) != ELEMENT_ATTRIBUTES[tag] or node.get("repeatCount") != "indefinite":
        return False
    duration, begin = node.get("dur"), node.get("begin")
    if (not re.fullmatch(rf"{NUMBER}s", duration) or not re.fullmatch(rf"{NUMBER}s", begin)
            or not 5.5 <= float(duration[:-1]) <= 120 or not -float(duration[:-1]) <= float(begin[:-1]) <= 0):
        return False
    times = node.get("keyTimes").split(";")
    if any(not re.fullmatch(UNIT_INTERVAL, value) for value in times):
        return False
    times = [float(value) for value in times]
    if times[0] != 0 or times[-1] != 1 or any(a >= b for a, b in zip(times, times[1:])):
        return False
    if tag == "animateMotion":
        return (node.get("calcMode") == "linear" and node.get("keyPoints") == "0;1;1"
                and len(times) == 3 and re.fullmatch(ROUTE, node.get("path")) is not None)
    return (node.get("attributeName") == "opacity"
            and node.get("values") in {"0;.85;.85;0;0", "0;0;.85;.85;0;0"}
            and len(times) == len(node.get("values").split(";")))


def validate_signal_cycles(root, motion):
    static_paths = {node.get("d") for node in root.iter(SVG + "path")}
    if not len(motion):
        raise ValueError("Missing engineering circuit signals.")
    for route in motion:
        if route.tag != SVG + "g" or len(route) != 2 or any(group.tag != SVG + "g" for group in route):
            raise ValueError("Invalid engineering circuit signal structure.")
        particle, endpoint = route
        moving = particle.findall(SVG + "animateMotion")
        fade = particle.findall(SVG + "animate")
        pulse = endpoint.findall(SVG + "animate")
        if (len(moving) != 1 or len(fade) != 1 or len(pulse) != 1 or endpoint.findall(SVG + "animateMotion")
                or particle.get("opacity") != "0" or endpoint.get("opacity") != "0"):
            raise ValueError("Invalid engineering circuit signal structure.")
        moving, fade, pulse = moving[0], fade[0], pulse[0]
        timing = tuple(moving.get(key) for key in ("dur", "begin", "repeatCount"))
        if any(tuple(node.get(key) for key in ("dur", "begin", "repeatCount")) != timing for node in (fade, pulse)):
            raise ValueError("Engineering circuit signal timing is inconsistent.")
        path = moving.get("path")
        travel, fade_times, pulse_times = (node.get("keyTimes").split(";") for node in (moving, fade, pulse))
        if (path not in static_paths or endpoint.get("transform") != f"translate({path.rsplit('L', 1)[-1]})"
                or fade.get("values") != "0;.85;.85;0;0" or pulse.get("values") != "0;0;.85;.85;0;0"
                or travel[1] != fade_times[2] or travel[1] != pulse_times[1] or fade_times[3] != pulse_times[2]):
            raise ValueError("Engineering circuit signal does not match its endpoint.")
    if sum(node.tag.removeprefix(SVG) in ANIMATION_TAGS for node in motion.iter()) != 3 * len(motion):
        raise ValueError("Unexpected engineering circuit animation.")


def validate_engineering_svg(source):
    validate_dashboard_frame(source, "engineering")


def validate_dashboard_frame(source, prefix):
    """Apply the same strict element, reference and animation rules to a dashboard."""
    validate_variable_height_svg(source, ENGINEERING_WIDTH)
    root = parse_card(source)
    if (root.get("role") != "img" or root.get("aria-labelledby") != f"{prefix}-title {prefix}-description"
            or len(root.findall(SVG + "title")) != 1 or len(root.findall(SVG + "desc")) != 1
            or root.find(SVG + "title").get("id") != f"{prefix}-title"
            or root.find(SVG + "desc").get("id") != f"{prefix}-description"
            or len(root.findall(SVG + "style")) != 1 or len(root.findall(SVG + "defs")) != 1):
        raise ValueError("Invalid engineering dashboard structure.")
    motion = root.find(f".//{SVG}g[@id='profile-circuit-motion']")
    if motion is None or motion.get("class") != "motion":
        raise ValueError("Missing engineering circuit motion layer.")
    motion_nodes = set(motion.iter())
    fixed_attributes = FIXED_ATTRIBUTES
    if prefix == "unified":
        fixed_attributes = FIXED_ATTRIBUTES | {"font-weight": {"400", "500", "600", "650", "700", "750"}}
    for node in root.iter():
        tag = node.tag.removeprefix(SVG)
        if tag not in ELEMENT_ATTRIBUTES or set(node.attrib) - ELEMENT_ATTRIBUTES[tag]:
            raise ValueError("Unsupported engineering SVG element or attribute.")
        if any(child.tag.removeprefix(SVG) not in ELEMENT_CHILDREN.get(tag, set()) for child in node):
            raise ValueError("Unexpected engineering SVG element structure.")
        if tag == "style" and node.text != STYLE:
            raise ValueError("Unexpected engineering stylesheet.")
        if tag not in {"title", "desc", "style", "text"} and (node.text or "").strip():
            raise ValueError("Unexpected engineering SVG markup.")
        if (node.tail or "").strip():
            raise ValueError("Unexpected engineering SVG text outside an element.")
        if tag in ANIMATION_TAGS:
            if node not in motion_nodes or not valid_animation(node, tag):
                raise ValueError("Invalid engineering circuit animation.")
            continue
        for key, value in node.attrib.items():
            # Only numeric geometry, internal paint and fixed presentation attributes
            # are used. Dynamic repository values occur exclusively as escaped text.
            if key in {"fill", "stroke", "stop-color"} and not re.fullmatch(PAINT, value):
                raise ValueError("Invalid engineering SVG paint.")
            if key in {"clip-path", "mask"} and not re.fullmatch(r"url\(#[A-Za-z][A-Za-z0-9_-]*\)", value):
                raise ValueError("Invalid engineering SVG reference.")
            if key == "style" and value != "mask-type: luminance":
                raise ValueError("Unexpected engineering SVG style attribute.")
            if key == "d" and not re.fullmatch(PATH, value):
                raise ValueError("Invalid engineering SVG path.")
            if key == "transform" and not re.fullmatch(rf"translate\({NUMBER} {NUMBER}\)", value):
                raise ValueError("Invalid engineering SVG transform.")
            if key in {"x", "y", "cx", "cy", "r", "rx", "width", "height", "x2", "y2", "font-size", "stroke-width"}:
                if (not re.fullmatch(NUMBER, value)
                        or (key in {"r", "rx", "width", "height", "font-size", "stroke-width"} and float(value) <= 0)):
                    raise ValueError("Invalid engineering SVG geometry.")
            if key in {"opacity", "fill-opacity", "stroke-opacity", "stop-opacity", "offset"} and not re.fullmatch(UNIT_INTERVAL, value):
                raise ValueError("Invalid engineering SVG opacity or offset.")
            if key == "id" and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", value):
                raise ValueError("Invalid engineering SVG identifier.")
            if key in fixed_attributes and value not in fixed_attributes[key]:
                raise ValueError("Invalid engineering SVG presentation attribute.")
    validate_signal_cycles(root, motion)


def preview_path(output_dir):
    resolved = output_dir.resolve()
    relative = resolved.relative_to(ROOT.resolve())
    if not relative.parts or not (relative.parts[0] == "preview" or relative.parts[0].startswith("preview-")):
        raise ValueError("Engineering previews must use a Git-ignored preview directory.")
    return resolved / ENGINEERING_CARD


def write_preview(target, source):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        raise ValueError("Engineering preview destination must be a regular file.")
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=target.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(source)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Engineering snapshot JSON")
    parser.add_argument("--output-dir", type=Path, default=PREVIEW_DIR)
    parser.add_argument("--synthetic", action="store_true", help="Visibly label a synthetic fixture")
    args = parser.parse_args()
    try:
        target = preview_path(args.output_dir)
        snapshot = read_json_file(args.input)
        source = engineering_dashboard_card(snapshot, synthetic_preview=args.synthetic)
        write_preview(target, source)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Engineering preview failed: {error}\n")
    print(f"Wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

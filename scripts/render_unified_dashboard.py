"""Compose project and engineering observations in one local dashboard preview.

Each section is validated independently. This renderer makes unavailable data
explicit; a future publication step must gate replacement on the section states
so an unavailable project observation cannot replace previously valid rows.
"""

import argparse
from dataclasses import dataclass
from math import cos, sin, tau
from pathlib import Path
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

if __package__:
    from .dashboard_logos import LOGO_HEIGHT, PROJECT_NAME_FONT_SIZE, logo_markup, technology_logo, validate_and_remove_logos
    from .profile_engineering import PROFILE_OWNER, VERIFIED_TEST_WORKFLOWS, validated_engineering
    from .profile_engineering_history import matching_history, validated_inventory, ci_failed, known_run_record, oldest_observation
    from .profile_projects import displayed_projects, validated_projects
    from .profile_json import read_json_file
    from .render_engineering import (ACCENT, CAUTION, CONCLUSIONS, FAILURE_LABELS, METRICS, PREVIEW_DIR,
                                     PRIMARY, SECONDARY, SUCCESS, FAILURE, WORKFLOW_LABELS, dashboard_frame,
                                     metric_display, metric_totals, preview_path, security_classified,
                                     validate_dashboard_frame, write_preview)
    from .render_profile_stats import (FULL_WIDTH_BODY_SIZE, FULL_WIDTH_HEADING_SIZE, FULL_WIDTH_METADATA_SIZE,
                                       parse_card, project_character_width, project_text,
                                       validate_variable_height_svg, wrap_project_text)
else:
    from dashboard_logos import LOGO_HEIGHT, PROJECT_NAME_FONT_SIZE, logo_markup, technology_logo, validate_and_remove_logos
    from profile_engineering import PROFILE_OWNER, VERIFIED_TEST_WORKFLOWS, validated_engineering
    from profile_engineering_history import matching_history, validated_inventory, ci_failed, known_run_record, oldest_observation
    from profile_projects import displayed_projects, validated_projects
    from profile_json import read_json_file
    from render_engineering import (ACCENT, CAUTION, CONCLUSIONS, FAILURE_LABELS, METRICS, PREVIEW_DIR,
                                    PRIMARY, SECONDARY, SUCCESS, FAILURE, WORKFLOW_LABELS, dashboard_frame,
                                    metric_display, metric_totals, preview_path, security_classified,
                                    validate_dashboard_frame, write_preview)
    from render_profile_stats import (FULL_WIDTH_BODY_SIZE, FULL_WIDTH_HEADING_SIZE, FULL_WIDTH_METADATA_SIZE,
                                       parse_card, project_character_width, project_text,
                                      validate_variable_height_svg, wrap_project_text)


UNIFIED_CARD = "security-project-engineering-dashboard.svg"
TITLE = "Security Projects & Engineering"
SHORT_LABELS = ("Security projects", "Automated testing", "Projects with CI", "Live integrations")
RING_HALO = """    <radialGradient id="unified-ring-halo" cx=".5" cy=".5" r=".5">
      <stop stop-color="#43BBD7" stop-opacity=".08"/>
      <stop offset=".82" stop-color="#43BBD7" stop-opacity=".19"/>
      <stop offset="1" stop-color="#43BBD7" stop-opacity="0"/>
    </radialGradient>"""


@dataclass(frozen=True)
class DashboardSections:
    projects: list | None
    project_status: str
    project_observed_at: str | None
    engineering: dict | None
    engineering_status: str
    retained: dict | None = None
    attempted_at: str | None = None
    repository_ids: dict | None = None


def resolve_dashboard_sections(snapshot, *, history=None):
    """Resolve section availability without requiring unrelated card metadata."""
    if snapshot is None:
        return DashboardSections(None, "uncollected", None, None, "uncollected")
    if (not isinstance(snapshot, dict) or type(snapshot.get("schema_version")) is not int
            or snapshot["schema_version"] != 1 or snapshot.get("github_login") != PROFILE_OWNER
            or type(snapshot.get("public_code_project_count")) is not int
            or snapshot["public_code_project_count"] < 0):
        return DashboardSections(None, "invalid", None, None, "invalid")

    project_observed_at = None
    try:
        projects = validated_projects(snapshot)
        project_status = "complete" if projects is not None else ("unavailable" if "projects" in snapshot else "uncollected")
        if projects is not None:
            project_observed_at = snapshot["projects"]["observed_at"]
    except (ValueError, TypeError, KeyError):
        projects, project_status = None, "invalid"

    try:
        observation = validated_engineering(snapshot)
        engineering_status = observation["status"] if observation is not None else "uncollected"
        # If both inventories claim to describe the same collection, the
        # optional engineering identities must agree with the verified projects.
        if projects is not None and observation is not None and observation["items"] is not None:
            if {item["name"] for item in projects} != {item["name"] for item in observation["items"]}:
                observation, engineering_status = None, "invalid"
        validated_inventory(snapshot, projects=projects, engineering=observation)
    except (ValueError, TypeError, KeyError):
        observation, engineering_status = None, "invalid"

    retained = {}
    attempted_at = observation["observed_at"] if observation is not None else None
    if history is not None and projects is not None:
        try:
            retained = matching_history(snapshot, history, projects=projects, engineering=observation)
        except (ValueError, TypeError, KeyError):
            retained = {}
        if ((observation is None or observation["items"] is None) and retained
                and len(retained) == len(projects)):
            observation = {"items": [record["item"] for record in retained.values()],
                           "observed_at": min(map(oldest_observation, retained.values()))}
            engineering_status = "retained"
    try:
        inventory = validated_inventory(snapshot, projects=projects)
    except (ValueError, TypeError, KeyError):
        inventory = None
    repository_ids = {item["name"]: item["repository_id"] for item in inventory or []}
    return DashboardSections(projects, project_status, project_observed_at, observation, engineering_status,
                             retained, attempted_at, repository_ids)


def utc_label(timestamp):
    return f"{timestamp[:10]} {timestamp[11:16]} UTC"


def section_heading(title, y, detail, *, available=True):
    return f'''  <text x="28" y="{y}" fill="{PRIMARY}" font-size="{FULL_WIDTH_BODY_SIZE}" font-weight="650">{escape(title)}</text>
  <text x="652" y="{y}" text-anchor="end" fill="{SECONDARY if available else CAUTION}" font-size="{FULL_WIDTH_METADATA_SIZE}" font-weight="400">{escape(detail)}</text>'''


def centered_text(lines, x, y, size, color, weight=400, *, step=18):
    return "\n".join(f'    <text x="{x}" y="{y + i * step}" text-anchor="middle" fill="{color}" '
                     f'font-size="{size}" font-weight="{weight}">{escape(line)}</text>'
                     for i, line in enumerate(lines))


def engineering_freshness(sections):
    observation = sections.engineering
    if observation is None:
        return "Invalid engineering metadata" if sections.engineering_status == "invalid" else "Engineering not collected"
    if sections.engineering_status == "retained":
        return f"Retained · oldest {utc_label(observation['observed_at'])}"
    time_label = "Attempted" if observation["items"] is None else "Collected"
    return f"{time_label} {utc_label(observation['observed_at'])} · {sections.engineering_status.title()}"


def radial_geometry(x, y):
    """Fixed concentric rings and ticks. No geometry encodes a metric value."""
    layers = [(59, "url(#unified-ring-halo)"), (50, "#31586B"), (48, "#0B1C2C"),
              (44, "#285169"), (43, "#102337"), (37, "#0C1928")]
    elements = ['      <g aria-hidden="true">']
    for radius, color in layers:
        elements.append(f'        <circle cx="{x}" cy="{y}" r="{radius}" fill="{color}"/>')
    for index in range(16):
        angle = tau * index / 16
        points = [f"{round(x + radius * cos(angle))} {round(y + radius * sin(angle))}" for radius in (51, 55)]
        color = ACCENT if index % 4 == 0 else "#426A80"
        elements.append(f'        <path d="M{points[0]}L{points[1]}" fill="none" stroke="{color}" stroke-width="1.5" stroke-linecap="round"/>')
    elements.append('      </g>')
    return '\n'.join(elements)


def uncertainty_labels(items):
    if items is None:
        return ["Unavailable"] * 4
    verified = [item for item in items if security_classified(item)]
    unreviewed = [item for item in items if not security_classified(item)]
    failed = sum(item["curated"].get("security_project", {}).get("status") == "unavailable" for item in unreviewed)
    unverified = len(unreviewed) - failed
    labels = []
    categories = [[], [(item["curated"]["test_suite"]["status"], {"present", "absent"}) for item in verified],
                  [(item["ci"]["status"], {"present", "absent"}) for item in verified],
                  [(item["curated"]["live_integration"]["status"], {"documented", "not_documented"}) for item in verified]]
    for states in categories:
        unavailable = failed + sum(state == "unavailable" for state, _ in states)
        unknown = unverified + sum(state not in known and state != "unavailable" for state, known in states)
        if unknown and unavailable:
            labels.append(f"{unknown:,} unverified · {unavailable:,} failed")
        elif unknown:
            labels.append(f"{unknown:,} unverified")
        elif unavailable:
            labels.append(f"{unavailable:,} unavailable")
        else:
            labels.append("")
    return labels


def engineering_overview(sections):
    items = sections.engineering["items"] if sections.engineering is not None else None
    elements = ['  <g id="unified-overview">']
    summary = [engineering_freshness(sections), "Radial geometry is decorative"]
    uncertainties = uncertainty_labels(items)
    shared = uncertainties[0] if len(set(uncertainties)) == 1 else ""
    if sections.engineering_status == "retained" and sections.attempted_at:
        summary.append(f"New collection attempted {utc_label(sections.attempted_at)}")
    for index, ((label, provenance), (confirmed, unknown)) in enumerate(zip(METRICS, metric_totals(items))):
        x = 106 + index * 156
        value, detail = metric_display(confirmed, unknown, provenance)
        # Match GitHub Activity's 46-unit radial value at its 49% README width.
        elements.extend([f'    <g id="unified-metric-{index + 1}">',
                         radial_geometry(x, 139),
                         centered_text([value], x, 151, 30.7, PRIMARY, 750),
                         centered_text(wrap_project_text(SHORT_LABELS[index], 144, 15), x, 211, FULL_WIDTH_BODY_SIZE, SECONDARY, 600)])
        uncertainty = uncertainties[index]
        if uncertainty and not shared:
            # Keep the existing single-line annotation slot. The description
            # carries the separate types and exact counts if both are present.
            estimated_width = sum(map(project_character_width, uncertainty)) * 12
            visible = uncertainty if estimated_width <= 144 else f"{unknown:,} unresolved"
            elements.append(centered_text([visible], x, 229, FULL_WIDTH_METADATA_SIZE, CAUTION))
        elements.append('    </g>')
        summary.append(f"{label}: {value} ({detail}; {uncertainty})" if uncertainty else f"{label}: {value} ({detail})")
    if shared:
        elements.append(centered_text([f"All metrics: {shared.lower()}"], 340, 229, FULL_WIDTH_METADATA_SIZE, CAUTION))
    elements.extend([centered_text(["Projects & tests: reviewed · CI: GitHub · Live: documented"], 340, 249, FULL_WIDTH_METADATA_SIZE, SECONDARY),
                     '  </g>'])
    return '\n'.join(elements), 249, [(168, 70)], ". ".join(summary)


def compact_project_row(project, y, index, *, repository_id=None, synthetic_preview=False):
    # Preserve the approved row geometry and wrapping at the original size.
    name = wrap_project_text(project["name"], 324, 18)
    release = project["latest_stable_release"]
    tag = release["tag"] if release else "No stable release"
    release_lines = wrap_project_text(tag, 130, 14)
    technology = technology_logo(project, repository_id=repository_id, synthetic_preview=synthetic_preview)
    language = wrap_project_text(project["primary_language"], 96, 13)
    # Reserve room for the language fallback even if the approved asset is missing.
    height = max(50, LOGO_HEIGHT + 12, len(name) * 22 + 12,
                 len(release_lines) * 17 + 14, len(language) * 16 + 12)
    middle = y + height // 2
    content = [f'    <g id="unified-project-row-{index}">']
    logo = None
    if technology:
        try:
            logo = logo_markup(technology, index, middle - LOGO_HEIGHT // 2)
        except (OSError, ValueError):
            pass
    if logo:
        content.append(logo)
    else:
        content.append(centered_text(language, 96, middle - (len(language) - 1) * 8 + 5, FULL_WIDTH_BODY_SIZE, SECONDARY, step=16))
    content.append(project_text(name, 162, middle - (len(name) - 1) * 11 + 6, PROJECT_NAME_FONT_SIZE, PRIMARY, 400, step=22))
    if release:
        badge_height = len(release_lines) * 17 + 10
        content.append(f'      <rect x="496" y="{middle - badge_height // 2}" width="140" height="{badge_height}" rx="7" fill="#132D40" stroke="#2D4B5D"/>')
    content.append(centered_text(release_lines, 566, middle - (len(release_lines) - 1) * 17 // 2 + 5,
                                 FULL_WIDTH_BODY_SIZE, ACCENT if release else SECONDARY, step=17))
    content.append('    </g>')
    return '\n'.join(content), height


def recent_projects(sections, y, *, synthetic_preview=False):
    projects = sections.projects
    if projects is not None:
        selected = displayed_projects(projects)
        collected = f"{len(selected):,} of {len(projects):,} · {utc_label(sections.project_observed_at)}"
    else:
        selected = []
        collected = {"invalid": "Invalid project metadata", "unavailable": "Project collection unavailable",
                     "uncollected": "Projects not collected"}[sections.project_status]
    fragments = [section_heading("Recent security projects", y, collected, available=projects is not None)]
    summary = [collected]
    panel_y = y + 12
    rows, geometry = [], []
    cursor = panel_y
    for index, project in enumerate(selected):
        if index:
            rows.append(f'    <path d="M44 {cursor}H636" fill="none" stroke="#2D4B5D" stroke-opacity=".72"/>')
        row, row_height = compact_project_row(project, cursor, index + 1,
            repository_id=(sections.repository_ids or {}).get(project["name"]), synthetic_preview=synthetic_preview)
        rows.append(row)
        geometry.append((cursor, min(row_height, 240)))
        cursor += row_height
        release = project["latest_stable_release"]
        summary.append(f"{project['name']}, {project['primary_language']}, {release['tag'] if release else 'No stable release'}")
    if not rows:
        message = "No qualifying public code projects" if projects is not None else "Project data unavailable"
        rows.append(centered_text([message], 340, cursor + 38, FULL_WIDTH_BODY_SIZE, SECONDARY))
        geometry.append((cursor, 66))
        cursor += 66
        summary.append(message)
    fragments.extend(['  <g id="unified-project-list">',
                      f'    <rect x="28" y="{panel_y}" width="624" height="{cursor - panel_y}" rx="12" fill="#0C1928" stroke="#2D4B5D"/>',
                      *rows, '  </g>'])
    return '\n'.join(fragments), cursor, geometry, ". ".join(summary)


def ci_symbol(x, y, color, conclusion):
    if conclusion == "success":
        path = f"M{x - 7} {y}L{x - 2} {y + 5}L{x + 8} {y - 6}"
    elif conclusion in {"failure", "startup_failure"}:
        path = f"M{x - 6} {y - 6}L{x + 6} {y + 6}"
    else:
        path = f"M{x - 6} {y}L{x + 6} {y}"
    paths = [path]
    if conclusion in {"failure", "startup_failure"}:
        paths.append(f"M{x + 6} {y - 6}L{x - 6} {y + 6}")
    return '\n'.join(f'      <path d="{route}" fill="none" stroke="{color}" stroke-width="2.5" stroke-linecap="round"/>' for route in paths)


def compact_ci_cell(item, x, y, index, *, prior=None, retained=False):
    ci = item["ci"]
    workflow = ci["workflow"]
    conclusion, detail = None, ""
    workflow_name = ("Unverified test workflow" if ci["status"] == "unverified"
                     else (workflow or VERIFIED_TEST_WORKFLOWS[item["name"]])["name"])
    historical = known_run_record(prior) if retained or ci_failed(item) else None
    if retained and workflow is not None and prior is not None:
        state_observed_at = prior["observed_at"]
    else:
        state_observed_at = None
    collection_detail = ""
    if workflow is None:
        state, status, color = {
            "absent": ("Workflow absent", "No workflow", SECONDARY),
            "unverified": ("Workflow unverified", "CI unverified", SECONDARY),
            "unavailable": ("Workflow unknown", "Workflow unavailable", CAUTION),
        }[ci["status"]]
        if ci["failure_reason"]:
            detail = FAILURE_LABELS[ci["failure_reason"]]
    else:
        state = WORKFLOW_LABELS[workflow["state"]]
        observation = ci["latest_completed_run"]
        if observation["status"] == "observed":
            run = observation["run"]
            conclusion = run["conclusion"]
            status, color = CONCLUSIONS[conclusion]
            detail = run["run_started_at"][:10] if run["run_started_at"] else "Execution date unknown"
        elif observation["status"] == "unavailable":
            status, color, detail = "Run unavailable", CAUTION, FAILURE_LABELS[observation["failure_reason"]]
        elif observation["status"] == "none":
            status, color = "No completed run", SECONDARY
        else:
            status, color = "Run unverified", SECONDARY

    if retained and workflow is not None:
        state = "Last known " + ("active" if workflow["state"] == "active" else WORKFLOW_LABELS[workflow["state"]].lower())
        if state_observed_at:
            collection_detail = f"Workflow state observed {utc_label(state_observed_at)}"
    if historical is not None:
        old_ci = historical["item"]["ci"]
        old_run = old_ci["latest_completed_run"]
        retained_detail = f"Retained observation collected {utc_label(historical['observed_at'])}"
        collection_detail = f"{collection_detail}, {retained_detail}" if collection_detail else retained_detail
        current_run = ci["latest_completed_run"]
        reason = ci["failure_reason"] or (current_run["failure_reason"] if current_run else None)
        if reason and not retained:
            collection_detail += f", current collection: {FAILURE_LABELS[reason]}"
        if old_run is not None and old_run["status"] == "observed":
            run = old_run["run"]
            conclusion = run["conclusion"]
            label, color = CONCLUSIONS[conclusion]
            status = f"Retained {label.lower()}"
            detail = run["run_started_at"][:10] if run["run_started_at"] else "Execution date unknown"
        elif old_run is not None and old_run["status"] == "none":
            status, color = "Retained: no run", SECONDARY

    # Keep the original line breaks and vertical alignment for all CI states.
    name = wrap_project_text(item["name"], 280, 18)
    status_lines = wrap_project_text(status, 248, 16)
    name_y = y + 23
    status_y = name_y + (len(name) - 1) * 22 + 23
    detail_y = status_y + (len(status_lines) - 1) * 20 + 20
    state_y = detail_y
    detail_width = sum(map(project_character_width, detail)) * 12
    state_width = sum(map(project_character_width, state)) * 12
    if detail_width + state_width + 12 > 280:
        state_y += 17
    elements = [f'    <g id="unified-ci-{index}">',
                project_text(name, x + 16, name_y, PROJECT_NAME_FONT_SIZE, PRIMARY, 400, step=22),
                ci_symbol(x + 24, status_y - 5, color, conclusion),
                project_text(status_lines, x + 40, status_y, FULL_WIDTH_BODY_SIZE, color, 700, step=20)]
    if detail:
        elements.append(project_text([detail], x + 16, detail_y, FULL_WIDTH_METADATA_SIZE, SECONDARY, 400, step=17))
    elements.append(f'      <text x="{x + 296}" y="{state_y}" text-anchor="end" fill="{ACCENT if workflow and workflow["state"] == "active" else SECONDARY}" font-size="{FULL_WIDTH_METADATA_SIZE}" font-weight="400">{escape(state)}</text>')
    if not security_classified(item):
        state_y += 17
        elements.append(project_text(["Security project unverified"], x + 16, state_y, FULL_WIDTH_METADATA_SIZE, CAUTION, 400, step=17))
    elements.append('    </g>')
    return '\n'.join(elements), max(84, state_y - y + 15), ", ".join(filter(None, (item["name"], workflow_name, state, status, detail, collection_detail)))


def continuous_integration(sections, y):
    items = sections.engineering["items"] if sections.engineering is not None else None
    workflows = sorted((item for item in items or [] if item["name"] in VERIFIED_TEST_WORKFLOWS),
                       key=lambda item: (item["name"].casefold(), item["name"]))
    panel_y = y + 12
    cursor = panel_y
    rows, geometry, summary = [], [], []
    for start in range(0, len(workflows), 2):
        cells = [compact_ci_cell(item, 28 + column * 312, cursor, start + column + 1,
                                 prior=(sections.retained or {}).get(item["name"]), retained=sections.engineering_status == "retained")
                 for column, item in enumerate(workflows[start:start + 2])]
        height = max(cell[1] for cell in cells)
        if start:
            rows.append(f'    <path d="M44 {cursor}H636" fill="none" stroke="#2D4B5D" stroke-opacity=".72"/>')
        if len(cells) == 2:
            rows.append(f'    <path d="M340 {cursor + 12}V{cursor + height - 12}" fill="none" stroke="#2D4B5D" stroke-opacity=".72"/>')
        for markup, _, description in cells:
            rows.append(markup)
            summary.append(description)
        geometry.append((cursor, min(height, 240)))
        cursor += height
    if not rows:
        message = "CI data unavailable" if items is None else (
            "No qualifying code projects" if not items else "No verified test workflows")
        rows.append(centered_text([message], 340, cursor + 47, FULL_WIDTH_BODY_SIZE, SECONDARY))
        geometry.append((cursor, 84))
        cursor += 84
        summary.append(message)
    fragments = [section_heading("CI status", y, "Latest completed · UTC"),
                 '  <g id="unified-ci-list">',
                 f'    <rect x="28" y="{panel_y}" width="624" height="{cursor - panel_y}" rx="12" fill="#0C1928" stroke="#2D4B5D"/>',
                 *rows, '  </g>']
    return '\n'.join(fragments), cursor, geometry, ". ".join(summary)


def unified_dashboard_card(snapshot, *, synthetic_preview=False, history=None):
    synthetic_preview = synthetic_preview or (isinstance(snapshot, dict) and snapshot.get("synthetic_preview") is True)
    sections = resolve_dashboard_sections(snapshot, history=history)
    overview, overview_bottom, overview_routes, overview_summary = engineering_overview(sections)
    projects, projects_bottom, project_routes, project_summary = recent_projects(sections, overview_bottom + 25,
                                                                                 synthetic_preview=synthetic_preview)
    ci, ci_bottom, ci_routes, ci_summary = continuous_integration(sections, projects_bottom + 25)
    subtitle = "Synthetic preview" if synthetic_preview else ""
    freshness = engineering_freshness(sections)
    header = f'  <text x="652" y="63" text-anchor="end" fill="{SECONDARY if sections.engineering_status == "complete" else CAUTION}" font-size="{FULL_WIDTH_METADATA_SIZE}" font-weight="400">{escape(freshness)}</text>\n'
    description = ". ".join(filter(None, (subtitle, overview_summary, project_summary, ci_summary)))
    source = dashboard_frame("unified", TITLE, description, subtitle,
                             '\n'.join((overview, projects, ci)), ci_bottom + 24,
                             overview_routes + project_routes + ci_routes,
                             synthetic_preview=synthetic_preview, header_right=header, extra_defs=RING_HALO,
                             title_size=FULL_WIDTH_HEADING_SIZE, subtitle_size=FULL_WIDTH_METADATA_SIZE)
    validate_unified_svg(source)
    return source


def validate_unified_svg(source):
    # The complete XML must pass the existing resource and reference checks.
    # Only independently pinned, exactly matched logo subtrees are removed
    # before the remaining dashboard passes the unchanged strict grammar.
    validate_variable_height_svg(source, 680)
    root = parse_card(source)
    validate_and_remove_logos(root)
    validate_dashboard_frame(ET.tostring(root, encoding="unicode"), "unified")


def unified_preview_path(output_dir):
    return preview_path(output_dir).with_name(UNIFIED_CARD)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Profile snapshot JSON")
    parser.add_argument("--output-dir", type=Path, default=PREVIEW_DIR / "unified-complete")
    parser.add_argument("--synthetic", action="store_true", help="Visibly label a synthetic fixture")
    args = parser.parse_args()
    try:
        target = unified_preview_path(args.output_dir)
        snapshot = read_json_file(args.input)
        source = unified_dashboard_card(snapshot, synthetic_preview=args.synthetic)
        write_preview(target, source)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Unified dashboard preview failed: {error}\n")
    print(f"Wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

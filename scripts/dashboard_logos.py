"""Embed the three reviewed local technology logo assets as exact vector artwork.

Only pinned assets are accepted. Editor metadata and local CSS/gradient
indirection are normalized without changing visible paths, paints or effects.
Logo subtrees are verified against these exact normalized assets in addition
to the full dashboard's existing external-resource and execution checks.
"""

from copy import deepcopy
from hashlib import sha256
import re
import xml.etree.ElementTree as ET

if __package__:
    from .render_profile_stats import FULL_WIDTH_BODY_SIZE, ROOT, SVG, parse_card
    from .profile_engineering_evidence import reviewed_identity
else:
    from render_profile_stats import FULL_WIDTH_BODY_SIZE, ROOT, SVG, parse_card
    from profile_engineering_evidence import reviewed_identity


ASSETS = ROOT / "assets" / "icons"
APPROVED_LOGOS = {
    "python": ("python.svg", "0305d6b2bb2e2761502d072e8e2db1248dbd1a99f51fb4b4bcb9e43c486ef6b2",
               "0 0 518.453333333 153.36"),
    "powershell": ("powershell.svg", "22afb9d9ee748f0ce305e2389ffcb1e1e7671cc0d259e515ecbf30d4b563512b",
                   "0 0 384 240"),
    "bash": ("bash.svg", "10dc1cdf6c774eedb060465a305dd51d4b7554fc3e8e2dbbaa67ba7323943217",
             "0 0 375.72 158.2"),
}
LOGO_WIDTH = 104
LOGO_HEIGHT = 36
LOGO_X = 44
PROJECT_NAME_FONT_SIZE = FULL_WIDTH_BODY_SIZE
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

# Phase 9.0 reviewed Bash implementations at f03f83f (FjordvikSecurityAudit)
# and a45f23c (SecurityAutomationToolkit). The current primary language must
# still be Shell. A generic Linguist Shell classification alone is ambiguous.
REVIEWED_BASH_PROJECTS = frozenset({"FjordvikSecurityAudit", "SecurityAutomationToolkit"})


def technology_logo(project, *, repository_id=None, synthetic_preview=False):
    language = project["primary_language"]
    if (language == "Shell" and project["name"] in REVIEWED_BASH_PROJECTS
            and (synthetic_preview or reviewed_identity(project["name"], repository_id))):
        return "bash"
    return {"Python": "python", "PowerShell": "powershell", "Bash": "bash"}.get(language)


def load_approved_logo(technology):
    filename, digest, _ = APPROVED_LOGOS[technology]
    data = (ASSETS / filename).read_bytes().replace(b"\r\n", b"\n")
    if sha256(data).hexdigest() != digest:
        raise ValueError("Technology logo differs from its reviewed local asset.")
    try:
        root = parse_card(data)
    except ET.ParseError as error:
        raise ValueError("Invalid technology logo XML.") from error
    if root.tag != SVG + "svg":
        raise ValueError("Invalid technology logo root.")
    return root


def style_properties(value):
    return dict(segment.split(":", 1) for segment in value.split(";") if segment)


def python_geometry(root, target):
    """Preserve the full Python lockup, including the trademark path."""
    definitions = root.find(SVG + "defs")
    by_id = {node.get("id"): node for node in definitions}
    group = root.find(SVG + "g")
    paths = list(group.findall(SVG + "path"))
    defs = ET.SubElement(target, SVG + "defs")
    # The visible paths reference three gradients. Resolve their local href
    # inheritance by copying the original stops instead of emitting href.
    used = {styles["fill"][5:-1] for path in paths
            if (styles := style_properties(path.get("style", "")))["fill"].startswith("url(#")}
    for identifier in sorted(used):
        gradient = by_id[identifier]
        base = by_id[gradient.get(XLINK_HREF)[1:]]
        normalized = ET.SubElement(defs, gradient.tag, {key: value for key, value in gradient.attrib.items()
                                                       if key != XLINK_HREF})
        for stop in base.findall(SVG + "stop"):
            ET.SubElement(normalized, SVG + "stop", {"offset": stop.get("offset"),
                                                    **style_properties(stop.get("style"))})
    visible = ET.SubElement(target, SVG + "g")
    # Path text has already been converted to outlines in the original file.
    # Its editor font declarations do not affect the visible geometry.
    paint = {"fill", "fill-opacity", "fill-rule", "opacity", "stroke", "stroke-width", "stroke-linecap",
             "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-opacity"}
    for path in paths:
        attributes = {"d": path.get("d"), **{key: value for key, value in style_properties(path.get("style")).items()
                                             if key in paint}}
        if "transform" in path.attrib:
            attributes["transform"] = path.get("transform")
        ET.SubElement(visible, SVG + "path", attributes)


def copy_geometry(node):
    """Copy the pinned PowerShell artwork, dropping only XML indentation."""
    result = ET.Element(node.tag, dict(node.attrib))
    for child in node:
        result.append(copy_geometry(child))
    return result


def namespace_logo_references(root, prefix):
    identifiers = {node.get("id"): prefix + node.get("id") for node in root.iter() if node.get("id")}
    for node in root.iter():
        for name, value in list(node.attrib.items()):
            if name == "id":
                node.set(name, identifiers[value])
            elif "url(" in value:
                node.set(name, re.sub(r"url\(#([A-Za-z0-9_-]+)\)",
                                      lambda match: f"url(#{identifiers[match.group(1)]})", value))


def logo_element(technology, index, top):
    root = load_approved_logo(technology)
    _, _, viewbox = APPROVED_LOGOS[technology]
    prefix = f"logo-{index}-{technology}-"
    group = ET.Element(SVG + "g", {"id": f"unified-logo-{index}-{technology}",
                                   "transform": f"translate({LOGO_X} {top})", "aria-hidden": "true"})
    # The full horizontal Python and Bash lockups require a light backdrop.
    # Use the same neutral plate for all three and keep the original proportions.
    ET.SubElement(group, SVG + "rect", {"width": str(LOGO_WIDTH), "height": str(LOGO_HEIGHT), "rx": "6", "fill": "#F5F9FF"})
    target = ET.SubElement(group, SVG + "svg", {"x": "4", "y": "2", "width": "96", "height": "32",
                                              "viewBox": viewbox, "preserveAspectRatio": "xMidYMid meet"})
    if technology == "python":
        python_geometry(root, target)
    elif technology == "bash":
        colors = {"cls-1": "#FFFFFF", "cls-2": "#2f3a3e", "cls-3": "#3ab14a"}
        for path in root.iter(SVG + "path"):
            ET.SubElement(target, SVG + "path", {"d": path.get("d"), "fill": colors[path.get("class")]})
    else:
        target.set("fill", root.get("fill"))
        for child in root:
            target.append(copy_geometry(child))
    namespace_logo_references(target, prefix)
    return group


def logo_markup(technology, index, top):
    return ET.tostring(logo_element(technology, index, top), encoding="unicode")


def validate_and_remove_logos(root):
    """Verify exact logo subtrees before applying the strict dashboard grammar.

    The caller first validates the complete XML for external references,
    executable content and unique identifiers. Removing a subtree here is
    permitted only after an exact match to the independently pinned artwork.
    """
    project_list = root.find(f"./{SVG}g[@id='unified-project-list']")
    rows = set(project_list.findall(SVG + "g")) if project_list is not None else set()
    parents = {child: parent for parent in root.iter() for child in parent}
    seen = set()
    for node in list(root.iter()):
        identifier = node.get("id", "")
        if not identifier.startswith("unified-logo-"):
            continue
        match = re.fullmatch(r"unified-logo-([1-5])-(python|powershell|bash)", identifier)
        parent = parents.get(node)
        position = re.fullmatch(r"translate\(44 ([0-9]+)\)", node.get("transform", ""))
        if (match is None or node.tag != SVG + "g" or parent not in rows or parent in seen or position is None
                or parent.get("id") != f"unified-project-row-{match[1]}" or (node.tail or "").strip()
                or int(position[1]) + LOGO_HEIGHT > int(root.get("height"))):
            raise ValueError("Unexpected technology logo placement.")
        # A logo is centered alongside the repository-name lines, rather than
        # being freely placed anywhere inside an otherwise valid SVG.
        name_lines = [text for text in parent.findall(SVG + "text")
                      if text.get("x") == "162" and text.get("font-size") == str(PROJECT_NAME_FONT_SIZE)]
        if not name_lines or any(not re.fullmatch(r"[0-9]+", text.get("y", "")) for text in name_lines):
            raise ValueError("Missing technology logo row geometry.")
        center = (int(name_lines[0].get("y")) + int(name_lines[-1].get("y"))) // 2 - 6
        if int(position[1]) + LOGO_HEIGHT // 2 != center:
            raise ValueError("Technology logo must be centered in its project row.")
        try:
            expected = logo_element(match[2], int(match[1]), int(position[1]))
        except OSError as error:
            raise ValueError("Reviewed technology logo is unavailable.") from error
        actual = deepcopy(node)
        actual.tail = None
        if ET.tostring(actual) != ET.tostring(expected):
            raise ValueError("Technology logo geometry does not match the reviewed artwork.")
        seen.add(parent)
        parent.remove(node)

"""Curated evidence from the reviewed public project revisions in Phase 9.0.

These are historical source and documentation observations, not measurements
made by the scheduled collector. LogVigil and SecOpsForge use the published
commit identities supplied in the verified baseline. Unknown repositories
receive unknown classifications and evidence until reviewed.
"""

from urllib.parse import quote

if __package__:
    from .profile_engineering import HISTORICAL_COUNTS, PROFILE_OWNER
    from .profile_projects import project_url
else:
    from profile_engineering import HISTORICAL_COUNTS, PROFILE_OWNER
    from profile_projects import project_url


# Each entry pins the public repository ID (verified from GitHub's public
# repository listing on 2026-12-29), reviewed revision, applicable version, and evidence
# paths. Counts are included only where the historical documentation reports
# them. An omitted count remains unknown.
REVIEWED_PROJECTS = {
    "FjordvikSecurityAudit": {
        "repository_id": 1488781705,
        "sha": "f03f83f5042ff36a7c8745ef41c02e2ce7861828", "version": "v1.0.0",
        "frameworks": [], "live": [], "docs": "README.md",
    },
    "HybridSecurityAutomation": {
        "repository_id": 1497964378,
        "sha": "e7d8dafa1b56d924f17820d26c887805665e4254", "version": "v1.2.0",
        "frameworks": ["unittest"], "tests": "tests", "docs": "DEVELOPMENT.md",
        "historical": {"total": 159, "passed": 159, "failed": 0, "errors": 0, "skipped": 0},
        "live": ["SSH collection", "PowerShell Direct collection"],
    },
    "LogVigil": {
        "repository_id": 1418614575,
        "sha": "460f9c5f7a56fb9562af5adea0a481aad062b07c", "version": "v1.1.0",
        "frameworks": ["pytest"], "tests": "tests", "docs": "README.md",
        "historical": {"passed": 420}, "live": ["SMB log import", "Local Ollama investigation"],
    },
    "NordhamnSecurityAnalyzer": {
        "repository_id": 1505745677,
        "sha": "34455d85aff33c06be072d3175c3bf4b5a26f0c5", "version": "v1.1.0",
        "frameworks": ["unittest"], "tests": "tests", "docs": "README.md",
        "historical": {"total": 13, "passed": 13, "failed": 0}, "live": [],
    },
    "SecOpsForge": {
        "repository_id": 1428755666,
        "sha": "8c9900ca93ddecadf752e13f8e268198215a2e84", "version": "v1.0.0",
        "frameworks": ["Pester"], "tests": "tests", "docs": "docs/lab-documentation.md",
        "historical_docs": "docs/testing.md", "historical": {"passed": 102, "failed": 0},
        "live": ["Microsoft Graph inventory", "Microsoft Defender inventory"],
    },
    "SecurityAutomationToolkit": {
        "repository_id": 1479104085,
        "sha": "a45f23c69a4cf0e616e02bfbb40b50fa7c1c23c3", "version": "v1.0.0",
        "frameworks": [], "live": [], "docs": "README.md",
    },
    "SecurityBaselineChecker": {
        "repository_id": 1491063757,
        "sha": "ec5de13582474477c7b8a4fe98564ae0c605fa97", "version": "v1.1.0",
        "frameworks": [], "live": [], "docs": "README.md",
    },
    "SecurityIdentityAnalyzer": {
        "repository_id": 1482006984,
        "sha": "26faad36e7a88ac509e713917ec1f640a46e661a", "version": "v1.1.0",
        "frameworks": [], "live": [], "docs": "README.md",
    },
    "SecurityLogAnalyzer": {
        "repository_id": 1479487924,
        "sha": "894213fd208a2322eaad0eebdc6547ce73c4f830", "version": "v1.1.0",
        "frameworks": ["Custom PowerShell harness"], "tests": "tests", "docs": "docs/testing.md",
        "historical": {"total": 44, "passed": 44, "failed": 0}, "live": [],
    },
}


def reference(name, reviewed, kind, path=None):
    location = "blob" if kind == "documentation" else "tree"
    sha = reviewed["sha"]
    suffix = "/" + quote(path, safe="/") if path else ""
    return {"kind": kind, "commit_sha": sha, "version": reviewed["version"],
            "location": location, "path": path,
            "url": f"{project_url(PROFILE_OWNER, name)}/{location}/{sha}{suffix}"}


def reviewed_identity(name, repository_id):
    reviewed = REVIEWED_PROJECTS.get(name)
    return reviewed is not None and type(repository_id) is int and reviewed["repository_id"] == repository_id


def curated_evidence(name, *, repository_id=None):
    reviewed = REVIEWED_PROJECTS.get(name)
    if repository_id is not None and not reviewed_identity(name, repository_id):
        reviewed = None
    evidence = {
        "security_project": {"status": "unverified", "source": None, "failure_reason": None},
        "test_suite": {"status": "unverified", "frameworks": None, "source": None, "failure_reason": None},
        "historical_tests": {"status": "unverified", "source": None, "failure_reason": None,
                             "reported_outcome": None, **dict.fromkeys(HISTORICAL_COUNTS)},
        "live_integration": {"status": "unverified", "integrations": None, "source": None,
                             "failure_reason": None},
    }
    if reviewed is None:
        return evidence

    frameworks = reviewed["frameworks"]
    evidence["security_project"].update(status="verified", source=reference(name, reviewed, "source"))
    evidence["test_suite"].update(status="present" if frameworks else "absent", frameworks=list(frameworks),
                                  source=reference(name, reviewed, "source", reviewed.get("tests")))
    integrations = reviewed["live"]
    evidence["live_integration"].update(status="documented" if integrations else "not_documented",
                                       integrations=list(integrations),
                                       source=reference(name, reviewed, "documentation", reviewed["docs"]))
    if "historical" in reviewed:
        evidence["historical_tests"].update(status="documented", reported_outcome="success",
                                            source=reference(name, reviewed, "documentation",
                                                             reviewed.get("historical_docs", reviewed["docs"])),
                                            **reviewed["historical"])
    return evidence


def validate_catalog_item(item):
    """Publication and retained records may claim only reviewed catalog evidence."""
    expected = curated_evidence(item["name"], repository_id=item["repository_id"])
    for key, entry in item["curated"].items():
        if entry["status"] not in {"unverified", "unavailable"} and entry != expected[key]:
            raise ValueError("Curated engineering claim does not match the reviewed repository evidence.")
    if item["ci"]["status"] == "present" and not reviewed_identity(item["name"], item["repository_id"]):
        raise ValueError("Test CI does not belong to the reviewed repository identity.")
    if item["ci"]["status"] == "absent" and not (reviewed_identity(item["name"], item["repository_id"])
            and REVIEWED_PROJECTS[item["name"]].get("verified_ci_absent") is True):
        raise ValueError("CI absence requires explicitly reviewed evidence.")

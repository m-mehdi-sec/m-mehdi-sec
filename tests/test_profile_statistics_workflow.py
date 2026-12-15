"""Verify the collection and publication checkout contract."""

import os
from pathlib import Path
import shutil
import subprocess
import textwrap
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "profile-statistics.yml"


def bash_executable():
    if os.name == "nt" and (git := shutil.which("git")):
        git_bash = Path(git).parent.parent / "bin" / "bash.exe"
        if git_bash.is_file():
            return str(git_bash)
    return shutil.which("bash")


class WorkflowTests(unittest.TestCase):
    def test_collection_reports_the_current_default_branch_checkout(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('cron: "37 * * * *"', workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("group: profile-statistics\n  cancel-in-progress: false", workflow)
        self.assertEqual(workflow.count("ref: refs/heads/${{ github.event.repository.default_branch }}"), 2)
        self.assertIn("source_sha: ${{ steps.compare.outputs.source_sha }}", workflow)
        self.assertIn('source_sha=$(git rev-parse HEAD)', workflow)
        self.assertIn('echo "source_sha=$source_sha" >> "$GITHUB_OUTPUT"', workflow)
        self.assertIn("SOURCE_SHA: ${{ needs.collect.outputs.source_sha }}", workflow)

    @unittest.skipUnless(bash_executable(), "Bash is required to exercise the publish guard")
    def test_publish_guard_compares_the_collected_sha_with_the_publish_checkout(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        publish_step = workflow.split("- name: Validate, commit and push changed cards\n", 1)[1]
        run = publish_step.split("        run: |\n", 1)[1]
        guard = textwrap.dedent(run.split("\n\n", 1)[0])
        script = 'git() { printf "%s\\n" "$PUBLISH_CHECKOUT_SHA"; }\n' + guard + '\necho "Ready to publish"\n'

        for checkout, expected in (
            ("collected", "Ready to publish"),
            ("advanced", "Skipping this snapshot."),
        ):
            with self.subTest(checkout=checkout):
                result = subprocess.run(
                    [bash_executable(), "--noprofile", "--norc", "-e", "-s"],
                    input=script.encode(), capture_output=True, check=True,
                    env=os.environ | {
                        "GITHUB_SHA": "older-trigger",
                        "SOURCE_SHA": "collected",
                        "PUBLISH_CHECKOUT_SHA": checkout,
                    },
                )
                output = result.stdout.decode()
                self.assertIn(expected, output)
                self.assertEqual("Ready to publish" in output, checkout == "collected")

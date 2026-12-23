"""End-to-end checks of the skill scripts on small repositories.

Needs an interpreter that can `import arcade_agent` (or ARCADE_AGENT_HOME set):

    python -m unittest discover -s tests
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
BEGIN, END = "===ARCADE_SUMMARY_JSON===", "===END_ARCADE_SUMMARY_JSON==="

# arcade-agent up to 0.7.0 cannot give the right verdict; the scripts then say so.
if os.environ.get("ARCADE_AGENT_HOME"):
    OUTDATED = not (Path(os.environ["ARCADE_AGENT_HOME"])
                    / "src/arcade_agent/parsers/jvm.py").is_file()
else:
    OUTDATED = importlib.util.find_spec("arcade_agent.parsers.jvm") is None

LAYERED_SPEC = {
    "components": [
        {"name": "api", "match": "**/api/**"},
        {"name": "store", "match": "**/store/**"},
    ],
    "forbid": [{"from": "api", "to": "store", "why": "đi qua service → đúng tầng"}],
}

# `Order.save` only delegates to the store. Package recovery moves it there, which
# hides the dependency domain -> store and with it the three-way cycle.
HIDDEN_CYCLE = {
    "shop/domain/order.py":
        "from shop.store.repo import write\n\n\nclass Money:\n    def add(self):\n"
        "        return Money()\n\n\ndef total():\n    return Money()\n\n\n"
        "def save_order():\n    return write()\n",
    "shop/service/orders.py":
        "from shop.domain.order import total\n\n\ndef place():\n    return check() + total()\n\n\n"
        "def check():\n    return 1\n",
    "shop/store/repo.py":
        "from shop.service.orders import check\n\n\ndef connect():\n    return 1\n\n\n"
        "def write():\n    return 1\n\n\ndef audit():\n    return connect() + check()\n",
}


class ScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        self.repo.mkdir()

    def write(self, files: dict[str, str]) -> None:
        for name, content in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.com",
                      "commit", "-qm", "seed"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def run_script(self, script: str, *args: str) -> tuple[int, dict]:
        """Run a script inside the repository; return (exit code, summary JSON)."""
        done = subprocess.run(
            [sys.executable, str(SCRIPTS / script), *args],
            cwd=self.repo, capture_output=True, text=True, encoding="utf-8",
        )
        self.assertIn(BEGIN, done.stdout, done.stderr)
        return done.returncode, json.loads(done.stdout.split(BEGIN)[1].split(END)[0])

    def assert_git_clean(self) -> None:
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=self.repo, check=True, capture_output=True, text=True,
        ).stdout
        self.assertEqual(status, "")

    @unittest.skipIf(OUTDATED, "needs an arcade-agent newer than 0.7.0")
    def test_guard_fails_on_a_forbidden_import_used_at_file_level(self) -> None:
        self.write({
            "shop/api/stock.py": "from shop.store.repo import Repo\n\nrepo = Repo()\n\n\n"
                                 "def get():\n    return repo.all()\n",
            "shop/store/repo.py": "class Repo:\n    def all(self):\n        return []\n",
            "architecture.spec.json": json.dumps(LAYERED_SPEC, ensure_ascii=False),
        })
        code, summary = self.run_script("guard.py", "check", ".")
        self.assertEqual((code, summary["verdict"]), (1, "FAIL"))
        self.assertIn("đi qua service → đúng tầng", summary["violations"][0]["message"])
        self.assert_git_clean()

    @unittest.skipIf(OUTDATED, "needs an arcade-agent newer than 0.7.0")
    def test_guard_passes_when_a_library_import_shares_a_name(self) -> None:
        self.write({
            "src/main/kotlin/shop/api/Routes.kt":
                "package shop.api\n\nimport io.ktor.server.routing.get\n\n"
                "fun routes() {\n    get()\n}\n",
            "src/main/kotlin/shop/store/Repo.kt":
                "package shop.store\n\nclass Repo {\n    fun get(): Int = 1\n}\n",
            "architecture.spec.json": json.dumps(LAYERED_SPEC),
        })
        code, summary = self.run_script("guard.py", "check", ".")
        self.assertEqual((code, summary["verdict"]), (0, "PASS"))
        self.assert_git_clean()

    def test_analyze_leads_with_the_folders(self) -> None:
        self.write(HIDDEN_CYCLE)
        _, summary = self.run_script("analyze.py", ".", "--no-open")

        self.assertEqual(summary["grouping"], "folders")
        self.assertEqual(
            {c["name"]: c["size"] for c in summary["components"]},
            {"Domain": 4, "Service": 2, "Store": 3},
        )
        cycles = [s for s in summary["smells"] if s["type"] == "Dependency Cycle"]
        self.assertEqual(len(cycles), 1)
        self.assertEqual(cycles[0]["components"], ["Domain", "Service", "Store"])

        recovered = summary["recovered"]
        self.assertEqual(
            recovered["moved_entities"],
            [{"entity": "shop.domain.order.save_order", "from": "Domain", "to": "Store"}],
        )
        self.assertEqual(recovered["hidden_dependencies"], ["Domain -> Store"])
        self.assertTrue((self.repo / "arcade-report" / "repo-pkg.html").is_file())
        self.assert_git_clean()

    def test_summary_report_sees_the_same_cycle(self) -> None:
        self.write(HIDDEN_CYCLE)
        _, summary = self.run_script("summary_report.py", ".")
        titles = " ".join(f["title"] for f in summary["findings"])
        self.assertIn("Dependency Cycle (Domain, Service, Store)", titles)

    def test_an_outdated_arcade_agent_is_reported(self) -> None:
        self.write(HIDDEN_CYCLE | {"architecture.spec.json": json.dumps(LAYERED_SPEC)})
        _, summary = self.run_script("guard.py", "check", ".")
        self.assertEqual(bool(summary.get("warnings")), OUTDATED)

    def test_mcp_check_keeps_its_warning_count(self) -> None:
        self.write(HIDDEN_CYCLE | {"architecture.spec.json": json.dumps(LAYERED_SPEC)})
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import guard_mcp; "
                "print('RESULT' + guard_mcp.check_architecture('.'))")
        done = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)], cwd=self.repo,
                              capture_output=True, text=True, encoding="utf-8")
        if "No module named 'mcp'" in done.stderr:
            self.skipTest("the mcp package is not installed")
        self.assertIn("RESULT", done.stdout, done.stderr)
        result = json.loads(done.stdout.split("RESULT")[1])
        self.assertEqual(result["warnings"], 0)
        self.assertEqual(bool(result.get("notices")), OUTDATED)

    def test_every_report_stays_out_of_git(self) -> None:
        self.write(HIDDEN_CYCLE)
        runs = {
            "compare_algorithms.py": [".", "--no-open", "--algorithms", "pkg,acdc"],
            "dsm.py": [".", "--no-open"],
            "export_c4.py": ["."],
            "interactive_report.py": [".", "--no-open"],
            "visualizer.py": [".", "--no-open"],
            "refactor_plan.py": ["."],
            "validate.py": ["."],
        }
        for script, args in runs.items():
            with self.subTest(script):
                self.run_script(script, *args)
                self.assert_git_clean()

    def test_queries_stay_out_of_git(self) -> None:
        self.write(HIDDEN_CYCLE)
        self.run_script("query.py", "summarize", ".")
        self.assert_git_clean()
        _, summary = self.run_script("query.py", "ask", ".", "component_of",
                                     "--entity", "shop.domain.order.save_order")
        self.assertIn("Domain", json.dumps(summary))

    def test_versions_are_compared_by_folder(self) -> None:
        self.write(HIDDEN_CYCLE)
        (self.repo / "shop/domain/order.py").write_text(
            HIDDEN_CYCLE["shop/domain/order.py"].replace("return write()", "return Money()"),
            encoding="utf-8")
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "commit", "-qam", "no store"], cwd=self.repo, check=True)
        # `--to` defaults to HEAD, which must not follow the checkout of `--from`.
        _, summary = self.run_script("diff_versions.py", ".", "--from", "HEAD~1")
        self.assertIn("Dependency Cycle", json.dumps(summary["fixed_smells"]))

    def test_another_algorithm_is_used_as_asked(self) -> None:
        self.write(HIDDEN_CYCLE)
        _, summary = self.run_script("analyze.py", ".", "--no-open", "-a", "acdc")
        self.assertEqual(summary["grouping"], "acdc")
        self.assertNotIn("recovered", summary)

    def test_an_existing_report_folder_is_left_as_it_is(self) -> None:
        self.write(HIDDEN_CYCLE | {"arcade-report/README.md": "kept in git on purpose\n"})
        self.run_script("analyze.py", ".", "--no-open")
        self.assertFalse((self.repo / "arcade-report" / ".gitignore").exists())


if __name__ == "__main__":
    unittest.main()

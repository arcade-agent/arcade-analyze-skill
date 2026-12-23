"""Shared helpers for the arcade-analyze skill scripts.

Every entry script (analyze.py, compare_algorithms.py, diff_versions.py,
query.py) needs the same thing up front: a working `import arcade_agent`.
Two ways to get there, in resolution order:

  1. A development checkout: --arcade-home flag, then $ARCADE_AGENT_HOME.
     The script must then run with that checkout's venv interpreter
     (`<home>/.venv/bin/python`, where tree-sitter, networkx, scipy, numpy
     and jinja2 live); we put <home>/src on sys.path ourselves rather than
     trusting the editable install, whose .pth can point at a stale path.
  2. The PyPI package: `pip install arcade-agent` (Python >= 3.12). If no
     checkout is configured and `arcade_agent` is importable in the running
     interpreter, the scripts just use it — plain `python3` works.

If neither is available, error out with guidance (no hardcoded path, so the
public repo never leaks a personal directory).
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

# The scripts print symbols and names that a Windows console code page cannot
# encode; without this, `guard.py check` ends in a traceback and exit code 1.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

# Markers the skill greps for to lift the machine-readable summary out of stdout.
SUMMARY_BEGIN = "===ARCADE_SUMMARY_JSON==="
SUMMARY_END = "===END_ARCADE_SUMMARY_JSON==="

_OUTDATED = (
    "This arcade-agent (0.7.0 or older) misses dependencies used only at file "
    "level and can match a library import to your own code by its last name. "
    "Treat a PASS, a FAIL or a missing dependency as unconfirmed until you upgrade."
)

# What the reader of a result must know about it; emit_summary() adds them.
warnings: list[str] = []


def resolve_home(cli_home: str | None) -> Path | None:
    """Resolve the arcade-agent checkout from flag or env; None if unset."""
    candidate = cli_home or os.environ.get("ARCADE_AGENT_HOME")
    if not candidate:
        return None
    home = Path(candidate).expanduser().resolve()
    if not (home / "src" / "arcade_agent").is_dir():
        sys.exit(
            f"[arcade-analyze] Could not find arcade_agent at {home}/src.\n"
            f"  Pass --arcade-home /path/to/arcade-agent or set ARCADE_AGENT_HOME."
        )
    return home


def bootstrap(cli_home: str | None) -> Path | None:
    """Make `import arcade_agent` work.

    A configured checkout (--arcade-home / $ARCADE_AGENT_HOME) wins: its src/
    goes on sys.path and the caller is expected to be running the checkout's
    venv interpreter. Otherwise fall back to a pip-installed arcade-agent in
    the running interpreter. Returns the checkout path, or None in pip mode.
    """
    home = resolve_home(cli_home)
    if home is not None:
        src = str(home / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        _warn_if_outdated()
        return home

    try:
        import arcade_agent  # noqa: F401 - probing the installed package
        _warn_if_outdated()
        return None
    except ImportError:
        hint = ""
        if sys.version_info < (3, 12):
            hint = (f"  Note: this interpreter is Python "
                    f"{sys.version_info.major}.{sys.version_info.minor}; "
                    "arcade-agent needs Python >= 3.12.\n")
        sys.exit(
            "[arcade-analyze] arcade-agent is not available.\n"
            "  Easiest: pip install arcade-agent   (needs Python >= 3.12),\n"
            "  then re-run this script with that interpreter.\n"
            + hint +
            "  Or use a development checkout: pass --arcade-home "
            "/path/to/arcade-agent\n"
            "  (or set ARCADE_AGENT_HOME) and run with its venv interpreter."
        )


def _warn_if_outdated() -> None:
    """Warn when arcade-agent predates the exact binding of imports.

    A checkout carries the version number of its last release, so look for the
    module that came with the change instead of comparing versions.
    """
    if importlib.util.find_spec("arcade_agent.parsers.jvm") is None:
        if _OUTDATED not in warnings:
            warnings.append(_OUTDATED)
            print(f"[arcade-analyze] WARNING: {_OUTDATED}", file=sys.stderr)


def add_common_args(parser: argparse.ArgumentParser) -> None:
    """Add the flags every script shares."""
    parser.add_argument(
        "--arcade-home", default=None,
        help="Path to the arcade-agent repo (overrides $ARCADE_AGENT_HOME).",
    )
    parser.add_argument(
        "--language", "-l", default=None,
        help="Language: java, kotlin, python, c, cpp, typescript, javascript, "
             "go, or multi. Auto-detected if omitted.",
    )


def open_in_browser(path: Path) -> None:
    """Best-effort open a file in the default browser. Never fails the run."""
    try:
        if sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        elif sys.platform.startswith("linux"):
            subprocess.run(["xdg-open", str(path)], check=False)
        elif sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001 - best-effort
        print(f"[arcade-analyze] Could not auto-open report: {exc}", file=sys.stderr)


def emit_summary(summary: dict) -> None:
    """Print the machine-readable summary block the skill parses from stdout."""
    if warnings:
        summary = {**summary, "warnings": warnings}
    print(f"\n{SUMMARY_BEGIN}")
    print(json.dumps(summary, indent=2, default=str))
    print(SUMMARY_END)


def _ignore_in_git(folder: Path) -> None:
    """Make git ignore a generated folder without touching the repo's own files."""
    ignore_file = folder / ".gitignore"
    if folder.is_dir() and not ignore_file.exists():
        try:
            ignore_file.write_text("# Written by arcade-analyze.\n*\n", encoding="utf-8")
        except OSError as exc:  # a read-only cache still serves its purpose
            print(f"[arcade-analyze] Could not write {ignore_file}: {exc}", file=sys.stderr)


def ignore_cache(source: str | Path) -> None:
    """Keep the parse cache in `source` out of `git status`.

    arcade-agent does this itself after 0.7.0.
    """
    _ignore_in_git(Path(source) / ".arcade-cache")


def report_path(output: str | None, default_name: str) -> Path:
    """Where to write a report: --output, else ./arcade-report/<default_name>.

    The default folder usually ends up inside the analyzed repository, so it is
    created with a .gitignore of its own. A folder that already exists is left
    as it is: its owner may track the reports on purpose.
    """
    if output:
        out = Path(output).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        return out
    folder = Path.cwd() / "arcade-report"
    if not folder.exists():
        folder.mkdir()
        _ignore_in_git(folder)
    return folder / default_name


# Generic directory names that aren't a useful project label on their own.
_GENERIC_DIR_NAMES = {
    "java", "kotlin", "scala", "main", "src", "srcs", "app", "lib",
    "source", "sources", "python", "py", "go", "cmd", "pkg",
}


def _friendly_name(source: str, fallback: str) -> str:
    """Derive a human project name. ingest() uses the dir basename, which for a
    Maven layout is 'java' (from src/main/java). Climb to the first meaningful
    ancestor so reports/filenames read 'arcade_core', not 'java'."""
    if source.startswith(("http://", "https://", "git@")):
        return fallback
    p = Path(source).expanduser().resolve()
    for cand in [p, *p.parents]:
        if cand.name and cand.name.lower() not in _GENERIC_DIR_NAMES:
            return cand.name
    return fallback


def ingest_and_parse(source: str, language: str | None,
                     source_root: str | None = None, use_cache: bool = True):
    """Run the shared front of the pipeline: ingest then parse.

    Returns (repo, graph). Exits with a clear message if nothing parseable is
    found. Imports happen here so callers only need to have called bootstrap().
    """
    from arcade_agent.tools.ingest import ingest
    from arcade_agent.tools.parse import parse

    # arcade-agent's ingest() treats source_root as relative to the cwd, not the
    # repo, which is surprising and breaks from other directories. For a local
    # source we join it ourselves and pass the resolved sub-path as the source;
    # for a git URL we hand it to ingest natively (can't join before cloning).
    native_source_root = source_root
    if source_root and Path(source).is_dir():
        source = str((Path(source) / source_root).resolve())
        native_source_root = None

    repo = ingest(source, language=language, source_root=native_source_root)
    repo.name = _friendly_name(source, repo.name)
    print(f"      {len(repo.source_files)} source files | "
          f"language={repo.language} | version={repo.version}", flush=True)
    if not repo.source_files:
        sys.exit("[arcade-analyze] No source files found. Check the path/language.")

    graph = parse(str(repo.path), language=repo.language,
                  files=[str(f) for f in repo.source_files], use_cache=use_cache)
    ignore_cache(repo.path)
    print(f"      {graph.num_entities} entities, {graph.num_edges} edges", flush=True)
    if graph.num_entities == 0:
        sys.exit("[arcade-analyze] No entities extracted. Nothing to recover.")
    return repo, graph


def recover_architecture(graph, algorithm: str = "pkg", num_clusters: int | None = None):
    """Recover components; `pkg` gives the folders (packages) as they are.

    arcade-agent's own `pkg` recovery goes one step further: an entity that only
    uses one other package is moved into that package ("facade refinement"). The
    move removes the very dependency it is based on, which can hide a cycle
    between two folders and raises RCI and TurboMQ. Without edges recovery has no
    reason to move anything, so what is left is the plain package grouping, with
    the depth and the component names arcade-agent chose.
    """
    from arcade_agent.tools.recover import recover

    if algorithm != "pkg":
        return recover(graph, algorithm=algorithm, num_clusters=num_clusters)
    return recover(dataclasses.replace(graph, edges=[]),
                   algorithm=algorithm, num_clusters=num_clusters)


def recovered_view(graph, folders) -> dict:
    """arcade-agent's refined `pkg` grouping, next to the folders it starts from.

    Returns its metrics and smells, the entities it moved to another component,
    and the dependencies between folders that no longer show because of that.
    """
    from arcade_agent.tools.compute_metrics import compute_metrics
    from arcade_agent.tools.detect_smells import detect_smells
    from arcade_agent.tools.recover import recover

    arch = recover(graph, algorithm="pkg")
    # Both groupings start from the same package groups, which "responsibility"
    # names; a component name can differ when a group ends up empty.
    folder_name = {c.responsibility: c.name for c in folders.components}
    recovered_name = {c.name: folder_name[c.responsibility] for c in arch.components}
    folder_of = {fqn: c.name for c in folders.components for fqn in c.entities}
    moved = [
        {"entity": fqn, "from": folder_of[fqn], "to": recovered_name[c.name]}
        for c in arch.components for fqn in c.entities
        if folder_of[fqn] != recovered_name[c.name]
    ]
    shown = {(recovered_name[a], recovered_name[b])
             for a, b in arch.component_dependencies(graph)}
    hidden = sorted(set(folders.component_dependencies(graph)) - shown)
    return {
        "num_components": len(arch.components),
        "metrics": [{"name": m.name, "value": m.value} for m in compute_metrics(arch, graph)],
        "smells": [{"type": smell_name(s), "severity": s.severity,
                    "components": [recovered_name.get(c, c) for c in s.affected_components]}
                   for s in detect_smells(arch, graph)],
        "moved_entities": sorted(moved, key=lambda m: m["entity"]),
        "hidden_dependencies": [f"{a} -> {b}" for a, b in hidden],
    }


def recover_bundle(source: str, language: str | None, source_root: str | None = None,
                   algorithm: str = "pkg", num_clusters: int | None = None,
                   use_llm: bool = False, use_cache: bool = True):
    """Run the full read path: ingest -> parse -> recover -> smells -> metrics.

    Returns a dict bundle with repo, graph, arch, smells, metrics. This is the
    common front-end for the architect-output scripts (summary, dsm, c4,
    refactor, validate, ...) so they don't each re-implement the pipeline.
    """
    from arcade_agent.tools.compute_metrics import compute_metrics
    from arcade_agent.tools.detect_smells import detect_smells

    repo, graph = ingest_and_parse(source, language, source_root, use_cache=use_cache)
    print(f"      recovering ({algorithm}) ...", flush=True)
    arch = recover_architecture(graph, algorithm, num_clusters)
    smells = detect_smells(arch, graph, use_llm=use_llm)
    metrics = compute_metrics(arch, graph)
    print(f"      {len(arch.components)} components, {len(smells)} smells", flush=True)
    return {"repo": repo, "graph": graph, "arch": arch,
            "smells": smells, "metrics": metrics}


def smell_name(smell) -> str:
    """Human-readable smell type. smell_type is a str-Enum whose .value is the
    clean label ('Dependency Cycle'); str(enum) gives 'SmellType.DEPENDENCY_CYCLE'."""
    return str(getattr(smell.smell_type, "value", smell.smell_type))

"""Decide which work a consumer tool needs before it moves to a new eedesigncore version.

A tool that pins eedesigncore (eedesignfootprints, eedesignsymbols, eedesignpanels) can move
its pin without a rebuild when no code that it runs has changed. This script answers that
question deterministically, in two steps.

``record`` runs one target of the tool (a generator, a command, a test run) under
``coverage`` with the pinned eedesigncore, and writes which eedesigncore scopes ran (by
qualified name, so the record does not depend on line numbers) and which eedesigncore data
files it opened. Run it with the tool's own Python:

    <tool python> scripts/consumer_impact.py record --target chip --out usage/chip.json \\
        -- -m eedesignfootprints.generators.chip --output-dir out --no-preview

``check`` compares two eedesigncore tags scope by scope and reports, for each recorded
target, the changed scopes that the target ran:

    python scripts/consumer_impact.py check --old v0.38.0 --new v0.46.3 usage/*.json

A scope is a module body, a class body or a function body. Two versions of a scope are
the same when their syntax trees are the same with docstrings, comments, formatting and
nested scopes left out; each nested scope is compared on its own. A scope ran when
coverage saw a line of its body run. A changed class body counts when the target
imported its module. A module body counts as changed when a statement of the old body is
missing or edited in the new one; added statements and added ``__all__`` names do not
count, and ``__version__`` is left out. A changed or removed data file counts when the target
opened it.

Several usage files with one target name (for example one per test file) count as one
target. A target with no impact needs no rebuild and no test of its output: only an install from
the new tag and an import. A target with an impact rebuilds its output and compares it
with the output of the old pin. ``record`` takes a script path in place of ``-m <module>``.
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import re
import subprocess
import sys
from pathlib import Path

PACKAGE = "eedesigncore"
SRC = f"src/{PACKAGE}"


# --- record ------------------------------------------------------------------------------


def _record(args: argparse.Namespace) -> int:
    import importlib.util
    import runpy
    from importlib import metadata

    import coverage

    # Find the package without importing it: an import before coverage starts would hide
    # every module body from the record.
    spec = importlib.util.find_spec(PACKAGE)
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit(f"{PACKAGE} is not installed in this Python")
    package_root = Path(list(spec.submodule_search_locations)[0]).resolve()
    opened: set[str] = set()

    def audit(event: str, event_args: tuple) -> None:
        if event == "open" and event_args and isinstance(event_args[0], str | Path):
            try:
                path = Path(event_args[0]).resolve()
            except (OSError, ValueError):
                return
            if (
                path.is_relative_to(package_root)
                and path.suffix not in (".py", ".pyc")
                and "__pycache__" not in path.parts
            ):
                opened.add(path.relative_to(package_root).as_posix())

    run = list(args.command)
    if run and run[0] == "--":
        run = run[1:]
    if not run or (run[0] == "-m" and len(run) < 2):
        raise SystemExit("record runs a module or a script: -- -m <module> [arguments] | <script>")
    cov = coverage.Coverage(source_pkgs=[PACKAGE], data_file=None, branch=False)
    sys.addaudithook(audit)
    module = run[1] if run[0] == "-m" else None
    sys.argv = [run[1], *run[2:]] if module else list(run)
    if not module:
        sys.path.insert(0, str(Path(run[0]).resolve().parent))
    cov.start()
    status = 0
    try:
        if module:
            runpy.run_module(module, run_name="__main__", alter_sys=True)
        else:
            runpy.run_path(run[0], run_name="__main__")
    except SystemExit as stop:
        status = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
    finally:
        cov.stop()
    data = cov.get_data()
    ran: dict[str, list[str]] = {}
    for measured in data.measured_files():
        path = Path(measured).resolve()
        if path.is_relative_to(package_root):
            rel = (Path(PACKAGE) / path.relative_to(package_root)).as_posix()
            table = scopes(path.read_text(encoding="utf-8"))
            ran[rel] = sorted({_scope_of_line(table, n) for n in data.lines(measured) or []})
    record = {
        "target": args.target,
        "eedesigncore_version": metadata.version(PACKAGE),
        # Absolute paths are cut to their file names: the record goes into a public repository.
        "command": [Path(a).name if Path(a).is_absolute() else a for a in run],
        "exit_status": status,
        "scopes": dict(sorted(ran.items())),
        "opened": sorted(f"{PACKAGE}/{p}" for p in opened),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    # The record is written either way, but a failed target is not a complete record of
    # what the target runs, so the exit status says so.
    return status


# --- scopes ------------------------------------------------------------------------------

_SCOPE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _body_without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


class _Hollow(ast.NodeTransformer):
    """Replace each nested scope by its header, so a scope's dump holds only its own code."""

    def _hollow(self, node: ast.AST) -> ast.AST:
        node = ast.copy_location(type(node)(**{f: getattr(node, f) for f in node._fields}), node)
        node.body = [ast.Pass()]  # type: ignore[attr-defined]
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:  # noqa: N802
        return self._hollow(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815
    visit_ClassDef = visit_FunctionDef  # noqa: N815


def _dump(statements: list[ast.stmt]) -> str:
    # Copy first: the transformer edits nested statements in place.
    module = ast.Module(
        body=[_Hollow().visit(copy.deepcopy(s)) for s in statements], type_ignores=[]
    )
    return ast.dump(module, annotate_fields=True, include_attributes=False)


def scopes(source: str) -> dict[str, tuple[str, int, int]]:
    """Each scope's qualified name, mapped to (normalized dump, first body line, last line).

    A function scope includes its own header (name, arguments, decorators, annotations),
    because a change there changes what its callers get.
    """
    tree = ast.parse(source)
    found: dict[str, tuple[str, int, int]] = {}
    module_body = _body_without_docstring(tree.body)
    found["<module>"] = (_dump(module_body), 1, max(1, len(source.splitlines())))

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _SCOPE_TYPES):
                name = f"{prefix}{child.name}"
                body = _body_without_docstring(child.body)
                header = ast.copy_location(
                    type(child)(**{f: getattr(child, f) for f in child._fields}), child
                )
                header.body = [ast.Pass()]
                dump = _dump([header]) + "||" + _dump(body)
                first = child.body[0].lineno
                found[name] = (dump, first, child.end_lineno or first)
                walk(child, name + ".")
            elif not isinstance(child, ast.expr):
                walk(child, prefix)

    walk(tree, "")
    return found


def _module_statements(source: str) -> list[str]:
    """The module body's own statements, one normalized dump each.

    ``__version__`` is left out: it changes in every release and no code path reads it to
    decide output. Each imported name is its own entry, so an added import does not count.
    ``__all__`` is reduced to its names, so that a name added to it does not count, while a
    name removed from it does.
    """
    out: list[str] = []
    for statement in _body_without_docstring(ast.parse(source).body):
        if isinstance(statement, _SCOPE_TYPES):
            continue
        if isinstance(statement, ast.Import | ast.ImportFrom):
            source_module = getattr(statement, "module", "") or ""
            level = getattr(statement, "level", 0)
            out.extend(
                f"import:{level}:{source_module}:{alias.name}:{alias.asname}"
                for alias in statement.names
            )
            continue
        if isinstance(statement, ast.Assign):
            targets = [t.id for t in statement.targets if isinstance(t, ast.Name)]
        elif isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
            targets = [statement.target.id]
        else:
            targets = []
        if "__version__" in targets:
            continue
        if "__all__" in targets and isinstance(statement.value, ast.List | ast.Tuple):
            names = [e.value for e in statement.value.elts if isinstance(e, ast.Constant)]
            out.extend(f"__all__:{name}" for name in names)
            continue
        out.append(_dump([statement]))
    return out


def module_body_changed(before: str, after: str) -> bool:
    """True when the new module body lacks a statement of the old one.

    A statement added to a module body (a new import, a new constant, a new name in
    ``__all__``) cannot change what existing code does unless changed code uses it, and
    changed code is found in its own scope. A removed or edited statement counts.
    """
    remaining = list(_module_statements(after))
    for statement in _module_statements(before):
        if statement in remaining:
            remaining.remove(statement)
        else:
            return True
    return False


def _scope_of_line(table: dict[str, tuple[str, int, int]], line: int) -> str:
    """The innermost scope whose body holds the line; header lines belong to the parent."""
    best, best_span = "<module>", None
    for name, (_, first, last) in table.items():
        if name == "<module>":
            continue
        if first <= line <= last and (best_span is None or last - first < best_span):
            best, best_span = name, last - first
    return best


# --- check -------------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    ).stdout


def _show(repo: Path, tag: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{tag}:{path}"], capture_output=True, check=False
    )
    return result.stdout.decode("utf-8") if result.returncode == 0 else None


def changed_scopes(repo: Path, old: str, new: str) -> tuple[dict[str, set[str]], set[str]]:
    """Changed scopes per changed .py file, and changed non-Python files, old to new."""
    names = _git(repo, "diff", "--name-status", "--no-renames", old, new, "--", SRC)
    py: dict[str, set[str]] = {}
    data: set[str] = set()
    for line in names.splitlines():
        status, path = line.split("\t", 1)
        rel = path[len("src/") :]
        if not path.endswith(".py"):
            data.add(rel)
            continue
        before, after = _show(repo, old, path), _show(repo, new, path)
        if before is None:
            continue  # a new module: only changed code that imports it can reach it
        if after is None:
            py[rel] = set(scopes(before))  # removed: every scope changed
            continue
        old_table, new_table = scopes(before), scopes(after)
        py[rel] = {
            name
            for name, (dump, _, _) in old_table.items()
            if name != "<module>" and (name not in new_table or new_table[name][0] != dump)
        }
        if module_body_changed(before, after):
            py[rel].add("<module>")
    return py, data


def _check(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    py, data = changed_scopes(repo, args.old, args.new)
    deps = [
        line
        for line in _git(repo, "diff", args.old, args.new, "--", "pyproject.toml").splitlines()
        if re.match(r"^[-+]\s*\"[A-Za-z0-9_.\-\[\]]+\s*[=<>~!]", line)
    ]
    report: dict = {
        "old": args.old,
        "new": args.new,
        "dependency_lines_changed": deps,
        "warnings": [],
        "targets": {},
    }
    any_impact = False
    for usage_path in args.usage:
        usage = json.loads(Path(usage_path).read_text(encoding="utf-8"))
        hits: list[str] = []
        for rel, ran in usage["scopes"].items():
            for scope in sorted(py.get(rel, set()) & set(ran)):
                hits.append(f"{rel}::{scope}")
        hits += [f"{p} (data file)" for p in usage.get("opened", []) if p in data]
        if usage.get("exit_status", 0) != 0:
            report["warnings"].append(
                f"{usage_path}: its target exited with status {usage['exit_status']}, so the "
                "record may miss code that a complete run reaches. Record it again."
            )
        if usage.get("eedesigncore_version") != args.old.lstrip("v"):
            report["warnings"].append(
                f"{usage_path}: recorded with eedesigncore {usage.get('eedesigncore_version')}, "
                f"not {args.old}. Code that only versions after the record reach is not seen."
            )
        merged = set(report["targets"].get(usage["target"], [])) | set(hits)
        report["targets"][usage["target"]] = sorted(merged)
        any_impact |= bool(hits)
    if deps:
        any_impact = True
    print(json.dumps(report, indent=1))
    return 1 if any_impact else 0


def _merge(args: argparse.Namespace) -> int:
    """Join records of one target (for example one per test file) into one record."""
    records = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.records]
    targets = {r["target"] for r in records}
    versions = {r["eedesigncore_version"] for r in records}
    if len(targets) != 1 or len(versions) != 1:
        raise SystemExit(f"records differ: targets {targets}, versions {versions}")
    ran: dict[str, set[str]] = {}
    for record in records:
        for rel, names in record["scopes"].items():
            ran.setdefault(rel, set()).update(names)
    merged = {
        "target": targets.pop(),
        "eedesigncore_version": versions.pop(),
        "command": [r["command"] for r in records],
        "exit_status": max(r["exit_status"] for r in records),
        "scopes": {rel: sorted(names) for rel, names in sorted(ran.items())},
        "opened": sorted({p for r in records for p in r.get("opened", [])}),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(merged, indent=1) + "\n", encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    rec = sub.add_parser("record", help="run one target under coverage and save its usage")
    rec.add_argument("--target", required=True)
    rec.add_argument("--out", required=True)
    rec.add_argument("command", nargs=argparse.REMAINDER)
    chk = sub.add_parser("check", help="report the changed code each recorded target ran")
    chk.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    chk.add_argument("--old", required=True)
    chk.add_argument("--new", required=True)
    chk.add_argument("usage", nargs="+")
    mrg = sub.add_parser("merge", help="join records of one target into one file")
    mrg.add_argument("--out", required=True)
    mrg.add_argument("records", nargs="+")
    args = parser.parse_args(argv)
    return {"record": _record, "check": _check, "merge": _merge}[args.action](args)


if __name__ == "__main__":
    sys.exit(main())

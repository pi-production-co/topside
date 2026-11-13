"""Run only the tests that your changes can affect, fast.

    python tools/test_changed.py              the tests that import anything you changed since your last commit
    python tools/test_changed.py --list       just show which tests it would run
    python tools/test_changed.py --since origin/main      compare with another point in the history instead of your last commit
    python tools/test_changed.py --all        every test (what to run before pushing); parallel when tblib is installed

How it decides: it asks git which files you changed or added, reads every test file's imports (without running anything), and picks the test files that
import a changed module of core/. A changed test file is always run. If you changed something almost everything depends on (models, settings, the URL list,
migrations, base templates) it says so and runs everything instead of guessing.

It reuses a saved test database (--keepdb), so after the first run a small batch takes seconds to start instead of a minute. The first run, and the first run after
a migration is added, is the slow one. Run with --fresh to throw the saved database away and rebuild it.
"""
import argparse
import ast
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "core" / "tests"
EVERYTHING = {"core/models.py", "core/apps.py", "core/tests/common.py", "config/settings.py", "config/urls.py", "core/roles.py", "core/admin.py"}
EVERYTHING_PREFIXES = ("core/migrations/", "templates/", "core/templates/admin/", "core/templatetags/", "static/", "core/static/")
PARALLEL_FROM = 12                   # run this many test files or more in parallel (starting extra processes costs about 20 seconds)


def git_lines(*args):
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line.strip()]


def changed_files(since):
    files = set(git_lines("diff", "--name-only", since))
    files |= set(git_lines("ls-files", "--others", "--exclude-standard"))
    return {f.replace("\\", "/") for f in files}


def imported_core_modules(path):
    """The names of core modules a test file imports, by reading it (never running it), plus any 'core.xxx' string such as a mock.patch target."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return {"*"}
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level in (1, 2) or mod == "core" or mod.startswith("core."):
                if mod in ("", "core"):
                    found.update(a.name for a in node.names)                          # from .. import a, b   /   from core import a
                else:
                    found.add(mod.split(".")[1] if mod.startswith("core.") else mod.split(".")[0])      # from ..a import x   /   from core.a import x
        elif isinstance(node, ast.Import):
            found.update(a.name.split(".")[1] for a in node.names if a.name.startswith("core.") and "." in a.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("core.") and node.value.count(".") >= 1:
            found.add(node.value.split(".")[1])                                        # "core.texting.something" in a mock.patch
    return found


def modules_rendering(template_names):
    """The core modules whose code names these templates, following {% include %} and {% extends %} upward (a changed partial matters to whoever includes it)."""
    queue, seen, mods = list(template_names), set(), set()
    html_files = [(t.name, t.read_text(encoding="utf-8", errors="replace")) for t in (ROOT / "core" / "templates").rglob("*.html")]
    py_files = [(m.stem, m.read_text(encoding="utf-8", errors="replace")) for m in (ROOT / "core").glob("*.py")]
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        mods |= {stem for stem, text in py_files if name in text}
        queue += [other for other, text in html_files if other != name and name in text]
    return mods


def url_names_by_view_module():
    """{view module: {url names}} read from config/urls.py, because tests reach a page through reverse("name"), not through an import."""
    out = {}
    tree = ast.parse((ROOT / "config" / "urls.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("path", "re_path") and len(node.args) >= 2):
            continue
        name = next((k.value.value for k in node.keywords if k.arg == "name" and isinstance(k.value, ast.Constant)), None)
        if not name:
            continue
        for sub in ast.walk(node.args[1]):
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id not in ("admin", "site"):
                out.setdefault(sub.value.id, set()).add(name)
    return out


def pick(changed):
    """-> (set of test module names, reason it should be everything or '')."""
    for f in sorted(changed):
        if f in EVERYTHING or f.startswith(EVERYTHING_PREFIXES):
            return None, f"{f} is used by almost everything"
    wanted = set()
    modules = {Path(f).stem for f in changed if f.startswith("core/") and f.endswith(".py") and "/tests/" not in f and f.count("/") == 1}
    pkg_modules = {f.split("/")[1] for f in changed if f.startswith("core/") and f.endswith(".py") and f.count("/") == 2 and "/tests/" not in f}      # core/demo/x.py -> demo
    templates = {Path(f).name for f in changed if f.startswith("core/templates/")}
    modules |= modules_rendering(templates)
    commands = {Path(f).stem for f in changed if f.startswith("core/management/commands/")}
    by_view = url_names_by_view_module()
    page_names = set().union(*(by_view.get(m, set()) for m in modules)) if modules else set()
    for test in sorted(TESTS.glob("test_*.py")):
        rel = test.relative_to(ROOT).as_posix()
        if rel in changed:
            wanted.add(test.stem)
            continue
        imported = imported_core_modules(test)
        if "*" in imported or imported & (modules | pkg_modules):
            wanted.add(test.stem)
            continue
        if templates or commands or page_names:
            text = test.read_text(encoding="utf-8", errors="replace")
            quoted = commands | page_names
            if any(t in text for t in templates) or any(f'"{q}"' in text or f"'{q}'" in text for q in quoted):
                wanted.add(test.stem)
    if (templates or commands) and not wanted:
        return None, "no test could be tied to the template or command you changed, so it is safer to run everything"
    return wanted, ""


def have_tblib():
    try:
        import tblib  # noqa: F401
        return True
    except ImportError:
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="run every test")
    ap.add_argument("--list", action="store_true", help="only list what would run")
    ap.add_argument("--since", default="HEAD", help="compare with this commit or branch (default: your last commit)")
    ap.add_argument("--fresh", action="store_true", help="rebuild the saved test database from scratch")
    ap.add_argument("--serial", action="store_true", help="never run in parallel")
    args = ap.parse_args()

    labels, reason = [], ""
    if args.all:
        reason = "you asked for everything"
    else:
        changed = changed_files(args.since)
        if not changed:
            print("No changes since", args.since, "so nothing to test. Use --all to run everything.")
            return 0
        wanted, reason = pick(changed)
        if wanted is not None:
            labels = [f"core.tests.{name}" for name in sorted(wanted)]
            print(f"{len(changed)} changed file(s) -> {len(labels)} test file(s):")
            for name in sorted(wanted):
                print("  ", name)
            if not labels:
                print("No test file imports what you changed. Nothing to run (use --all to be sure).")
                return 0
    if reason:
        print(f"Running every test: {reason}.")
    if args.list:
        return 0

    cmd = [sys.executable, "manage.py", "test", "--noinput"]
    if not args.fresh:
        cmd.append("--keepdb")
    many = not labels or len(labels) >= PARALLEL_FROM
    if many and not args.serial:
        if have_tblib():
            cmd += ["--parallel", str(min(4, os.cpu_count() or 1))]
        else:
            print("Tip: pip install -r requirements-dev.txt makes a big run about twice as fast (it installs tblib, which allows parallel runs).")
    cmd += labels
    if args.fresh:
        import tempfile
        for leftover in Path(tempfile.gettempdir()).glob("topside_test*.sqlite3"):       # the saved test database and the copies parallel runs make
            leftover.unlink(missing_ok=True)
    print("\n" + " ".join(cmd[1:]) + "\n")
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())

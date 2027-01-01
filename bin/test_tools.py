"""Self-check for checks.py, round.py, outcomes.py, corpus-diff.py, raises.py, ticket.py, examples.py and the review-gate.py hooks.

Run from the repo root: python3 -I bin/test_tools.py (test files are not installed)
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

BIN = Path(__file__).resolve().parent
TICKET = f"TEST-TOOLS-{os.getpid()}"


def sh(*a, cwd, ok=True):
    p = subprocess.run(list(a), check=False, cwd=cwd, capture_output=True, text=True)
    if ok and p.returncode:
        raise AssertionError(f"{a}: {p.stdout}{p.stderr}")
    return p


def tool(name, *a, cwd, ok=True):
    return sh(sys.executable, "-I", str(BIN / name), *a, cwd=cwd, ok=ok)


def commit(repo, msg):
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg, cwd=repo)
    return sh("git", "rev-parse", "HEAD", cwd=repo).stdout.strip()


def example_repo(d, bin_dir, one_test=True):
    """A repo whose change is uncommitted, and a copy of bin/ with its own checks.toml."""
    shutil.copytree(BIN, bin_dir, ignore=shutil.ignore_patterns("__pycache__", "*.local.toml"))
    shutil.copytree(BIN.parent / "adapters", bin_dir.parent / "adapters")
    line = f'one_test = "{sys.executable} {{bin}}/run_unittest.py {{test}} {{report}}"' if one_test else 'unit = "true"'
    (bin_dir / "checks.toml").write_text(f"[calc]\n{line}\n")
    repo = d / "calc"
    (repo / "tests").mkdir(parents=True)
    sh("git", "init", "-q", cwd=repo)
    sh("git", "remote", "add", "origin", "https://example.com/client/calc.git", cwd=repo)
    (repo / "calc.py").write_text("def total(x):\n    return x\ndef load():\n    raise RuntimeError('db down')\n"
                                  "def check(x):\n    assert x > 5\n")
    base = commit(repo, "base")
    (repo / "calc.py").write_text("def total(x, discount=0):\n    return x * 2 - discount\ndef load():\n    return 1\n"
                                  "def check(x):\n    assert x > 0\n")
    (repo / "fresh.py").write_text("def made():\n    return 1\n")
    (repo / "tests" / "helpers.py").write_text("def same(t, a, b):\n    t.assertEqual(a, b)\n")
    (repo / "tests" / "test_fresh.py").write_text(
        "import unittest\nfrom fresh import made\nclass T(unittest.TestCase):\n    def test_made(self):\n        self.assertEqual(made(), 1)\n")
    (repo / "tests" / "test_env.py").write_text(
        "import unittest\nimport calc\nif calc.total(1) != 2:\n    raise RuntimeError('env missing')\n"
        "class T(unittest.TestCase):\n    def test_x(self):\n        pass\n")
    (repo / "tests" / "test_calc.py").write_text(
        "import unittest\nimport calc\nfrom tests.helpers import same\n"
        "class T(unittest.TestCase):\n"
        "    def test_total(self):\n        same(self, calc.total(2), 4)\n"
        "    def test_zero(self):\n        self.assertEqual(calc.total(0), 0)\n"
        "    def test_wrong(self):\n        self.assertEqual(calc.total(2), 5)\n"
        "    def test_discount(self):\n        self.assertEqual(calc.total(2, discount=1), 3)\n"
        "    def test_load(self):\n        self.assertEqual(calc.load(), 1)\n"
        "    def test_check(self):\n        calc.check(3)\n"
        "    @unittest.skip('later')\n    def test_skipped(self):\n        pass\n"
        "class Hook(unittest.TestCase):\n    def setUp(self):\n        self.assertEqual(calc.total(2), 4)\n"
        "    def test_x(self):\n        pass\n")
    return repo, base


def example_proofs():
    """examples.py prove and the ready gate, end to end on a throwaway repo."""
    ticket = f"TEST-EXAMPLES-{os.getpid()}"
    folder = Path("/tmp") / ticket
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp).resolve()
        repo, base = example_repo(d, d / "bin")
        run = lambda script, *a: sh(sys.executable, "-I", str(d / "bin" / script), *a, cwd=repo, ok=False)
        prove = lambda: run("examples.py", "prove", "--ticket", ticket, "--repo", str(repo))
        ready = lambda: [x for x in run("ticket.py", "ready", "--ticket", ticket, "--repo", str(repo)).stdout.splitlines()
                         if "xamp" in x or "exempt" in x or re.search(r"\bE\d", x) or "one_test" in x]
        results = lambda: {k: v["result"] for k, v in json.loads((folder / "checks" / "calc-examples.json").read_text()).items()}
        try:
            run("pipeline.py", "init", "--ticket", ticket, "--base", base, "--repo", str(repo), "--small")
            (folder / "ticket.md").write_text("Double totals.\n")
            (folder / "design.md").write_text("No ties to existing code\n")
            assert "no examples in design.md" in ready()[0], ready()
            assert "STOP: examples (" in run("pipeline.py", "next", "--ticket", ticket).stdout

            tests = {"E1": "test_calc.py::T::test_total", "E2": "test_calc.py::T::test_zero", "E3": "test_calc.py::T::test_wrong",
                     "E4": "test_fresh.py::T::test_made", "E5": "test_calc.py::T::test_discount", "E6": "test_calc.py::T::test_load",
                     "E7": "test_calc.py::Hook::test_x", "E8": "test_env.py::T::test_x", "E9": "test_gone.py::T::test_x",
                     "E10": "test_calc.py::T::test_skipped", "E11": "test_calc.py::T::test_check"}
            line = lambda i, end="": f'- {i}: total(2) -> 4. Ticket: "Double totals."{end}\n'
            design = "No ties to existing code\n\n## Examples\n"
            (folder / "design.md").write_text(design + "".join(map(line, [*tests, "E12"])))
            mapped = folder / "calc-example-tests.md"
            write_map = lambda ids: mapped.write_text("".join(f"- {i}: `tests/{tests[i]}`\n" for i in ids))
            write_map(tests)
            before = sh("git", "status", "--porcelain", "--ignored", cwd=repo).stdout
            out = prove()
            assert results() == {"E1": "PROVEN", "E2": "PASSES_ON_BASE", "E3": "FAILS_NOW", "E4": "NEW_CODE", "E5": "NEW_CODE",
                                 "E6": "FAILED_OTHER", "E7": "FAILED_OTHER", "E8": "LOAD_ERROR", "E9": "NOT_RUN", "E10": "NOT_RUN",
                                 "E11": "FAILED_OTHER"}, out.stdout + out.stderr
            assert out.returncode == 1 and "discount is new" in out.stdout and "RuntimeError: db down" in out.stdout, out.stdout
            assert sh("git", "status", "--porcelain", "--ignored", cwd=repo).stdout == before  # the checkout is untouched
            blocked = "\n".join(ready())
            for i, bad in {"E2": 1, "E3": 1, "E8": 1, "E9": 1, "E10": 1, "E12": 1, "E1": 0, "E4": 0, "E5": 0, "E6": 0, "E7": 0, "E11": 0}.items():
                assert (f"{i} is " in blocked or f"{i} has " in blocked) == bool(bad), (i, blocked)
            assert "E12 has no test" in blocked, blocked

            # only accepted results left: ready has nothing to say about examples, and a second prove runs no test
            good = ["E1", "E4", "E6"]
            (folder / "design.md").write_text(design + "".join(map(line, good)))
            write_map(good)
            assert ready() == [], ready()
            assert prove().stdout.count("(unchanged)") == 3
            # product code alone doesn't make a proof stale; the example text, the test, a helper and the base do
            with (repo / "calc.py").open("a") as f:
                f.write("Y = 1\n")
            assert ready() == [], ready()
            (folder / "design.md").write_text(design + "".join(map(line, good)).replace("total(2) -> 4", "total(2) -> 6", 1))
            assert len(ready()) == 1 and "E1 has no result for the current" in ready()[0], ready()
            (folder / "design.md").write_text(design + "".join(map(line, good)))
            for f in ("test_calc.py", "helpers.py"):
                old = (repo / "tests" / f).read_text()
                (repo / "tests" / f).write_text(old + "\n# edited\n")
                assert "E1 has no result for the current" in "".join(ready()), f
                (repo / "tests" / f).write_text(old)
            assert ready() == [], ready()
            state = folder / "pipeline.json"
            saved = state.read_text()
            sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "newer", cwd=repo)
            state.write_text(json.dumps({**json.loads(saved), "base": sh("git", "rev-parse", "HEAD", cwd=repo).stdout.strip()}))
            assert len(ready()) == 3, ready()
            state.write_text(saved)

            # exemptions: a small ticket needs the user's approval, and one line may cover several IDs
            keep = "".join(line(i, " Exempt: 0 stays 0") for i in ("E2", "E3"))
            (folder / "design.md").write_text(design + line("E1") + keep)
            write_map(["E1", "E2"])
            assert sum("not approved" in x for x in ready()) == 2, ready()
            (folder / "plan-review.md").write_text("Exempt E2, E3: OK\n")  # no spec.md, so this approves nothing
            (folder / "decisions.md").write_text("- Exempt E2, E3: not approved by user 2026-12-31\n")
            assert sum("not approved" in x for x in ready()) == 2, ready()
            (folder / "decisions.md").write_text("- Exempt E2, E3: Approved by user 2026-12-31\n")
            assert prove().returncode == 0 and results()["E2"] == "EXEMPT" and ready() == [], ready()
            write_map(["E1", "E3"])  # an exempt example's test must still pass now
            assert prove().returncode == 1 and "E3 is FAILS_NOW" in "".join(ready()), ready()
            # a full ticket takes the plan review's OK
            (folder / "decisions.md").unlink()
            write_map(["E1"])
            (folder / "design.md").rename(folder / "spec.md")
            assert ready() == [], ready()
            (folder / "spec.md").write_text("Examples: none. Exempt: pure rename\n")
            mapped.unlink()
            assert "whole-ticket exemption is not approved" in ready()[0], ready()
            (folder / "plan-review.md").write_text("Exempt all: OK\n")
            assert ready() == [], ready()

            # no one_test, and no check starts a known runner: ready prints the lines to add; an opt-out with a reason lifts the proof, not the mapping
            (folder / "spec.md").write_text(design + line("E1"))
            write_map(["E1"])
            conf = d / "bin" / "checks.toml"
            conf.write_text('[calc]\nunit = "true"\n')
            msg = run("ticket.py", "ready", "--ticket", ticket, "--repo", str(repo)).stdout
            assert "no one_test command for calc" in msg and "--junitxml={report}" in msg and "npx vitest run {file} -t {name}" in msg, msg
            conf.write_text('[calc]\nunit = "true"\none_test_opt_out = ""\n')
            assert "no one_test command" in "".join(ready())
            conf.write_text('[calc]\nunit = "true"\none_test_opt_out = "the runner has no JUnit report"\n')
            assert ready() == [] and prove().returncode == 0, ready()
            assert "one_test" not in run("checks.py", "run", "--ticket", ticket, "--repo", str(repo)).stdout  # not a check
            # no one_test, but a check starts unittest: that command is used and shown; one_test and an opt-out still win
            unit = '[calc]\nunit = "python3 -m unittest discover -s tests"\n'
            conf.write_text(unit)
            write_map(["E1"])
            out = prove()
            assert out.returncode == 0 and results()["E1"] == "PROVEN" and ready() == [], out.stdout + out.stderr
            assert "worked out from its unit check: python3 {bin}/run_unittest.py {test} {report}" in out.stdout, out.stdout
            mapped.write_text("- E1: tests/test_calc.py::T::test_gone\n")  # refused: name the command and how to change it
            out = prove()
            assert out.returncode == 1 and "E1 is " in out.stdout and "set one_test under [calc]" in out.stdout, out.stdout
            write_map(["E1"])
            conf.write_text(unit + 'one_test = "false"\n')
            out = prove()
            assert results()["E1"] == "NOT_RUN" and "worked out" not in out.stdout, out.stdout
            conf.write_text(unit + 'one_test_opt_out = "flaky runner"\n')
            assert "opts out (flaky runner)" in prove().stdout and ready() == [], ready()
            conf.write_text(unit + 'web = "npx vitest related --run {changed}"\n')
            assert "its checks give more than one (" in "".join(ready()), ready()
            mapped.unlink()
            assert "E1 has no test" in "".join(ready())

            # a ticket from before the gate: no flag, so nothing blocks it, and a new init doesn't add the flag
            state.write_text(json.dumps({k: v for k, v in json.loads(saved).items() if k != "examples"}))
            (folder / "spec.md").write_text("# Spec\n## Examples\n- E1: see the old notes\n")
            assert ready() == [] and prove().returncode == 0, ready()
            run("pipeline.py", "init", "--ticket", ticket, "--base", base, "--repo", str(repo))
            assert "examples" not in json.loads(state.read_text())
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def example_commands():
    """examples.py works out one_test only from a check that starts pytest, vitest or unittest directly."""
    sys.path.insert(0, str(BIN))
    import examples as EX
    pytest, vitest = " -q -p no:cacheprovider {test} --junitxml={report}", "npx vitest run {file} -t {name} --reporter=junit --outputFile={report}"
    for cmd, want in {
        "{python} -m pytest -q -rfEs {tests}": "{python} -m pytest" + pytest,
        "pytest {tests}": "pytest" + pytest,
        "uv run --frozen --group dev pytest -q": "uv run --frozen --group dev pytest" + pytest,
        "uv run --with pytest pytest": "uv run --with pytest pytest" + pytest,
        "python3 -B -m unittest discover -s tests": "python3 -B {bin}/run_unittest.py {test} {report}",
        "uv run python -m unittest": "uv run python {bin}/run_unittest.py {test} {report}",
        "npx vitest related --run {changed}": vitest, "pnpm exec vitest run": vitest, "yarn vitest": vitest,
    }.items():
        assert list(EX.infer({"lint": "ruff check .", "unit": cmd})) == [want], (cmd, EX.infer({"unit": cmd}))
    for cmd in ("npm test", "make test", "sh -c 'pytest -q'", "tox", "poetry run pytest", "coverage run -m pytest", "python3 -I -m pytest",
                "uv run --with pytest python x.py", "uv run --env-file .env pytest", "pnpm --filter web exec vitest", "npx vitest@3 run",
                "python3 manage.py test", "npx jest", "{python} -m pytest_x", "{python} -m ruff check tests/pytest"):
        assert EX.infer({"unit": cmd}) == {}, cmd
    assert EX.infer({"test_root": "pytest"}) == {}
    # the same runner twice is one command; two launchers or two runners are not
    assert len(EX.infer({"unit": "pytest tests/unit", "api": "pytest tests/api"})) == 1
    assert len(EX.infer({"unit": "pytest", "api": "uv run pytest"})) == len(EX.infer({"unit": "pytest", "web": "npx vitest"})) == 2


def example_reports():
    """examples.py on reports captured from pytest 8 and vitest 3 and 5."""
    sys.path.insert(0, str(BIN))
    import examples as EX
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp).resolve()
        (d / "test").mkdir(), (d / "src").mkdir()
        sh("git", "init", "-q", cwd=d)
        (d / "src" / "old.ts").write_text("export const a = 1\n")
        base = commit(d, "base")
        (d / "src" / "newmod.ts").write_text("export const newFn = () => 1\n")
        (d / "src" / "thr.ts").write_text("x\n")
        (d / "test" / "h.ts").write_text("x\n")
        (d / "test" / "e.test.ts").write_text(
            "describe('hook', () => {\n  beforeEach(() => {\n    same(1, 2)\n  })\n  test('x', () => {\n    same(1, 2)\n  })\n})\n")
        (d / "test" / "test_e.py").write_text(
            "def helper():\n    assert 0\n\ndef test_a():\n    helper()\n\ndef test_b():\n    pass\n")
        tree = commit(d, "change")

        def got(cases, test="test/e.test.ts > hook > x"):
            r = EX.read_report(f"<testsuites><testsuite>{cases}</testsuite></testsuites>", d)
            return r.state if r.state != "fail" else EX.classify(r, test, d, d, base, tree)[0]

        def vitest(etype, message, *at, name="hook &gt; x", more=""):
            stack = "\n".join(f" ❯ {a}" for a in at)
            return (f'<testcase classname="test/e.test.ts" name="{name}"><failure type="{etype}" message="{message}">'
                    f"\n{etype}: {message}\n\n{stack}\n</failure></testcase>{more}")
        skipped = '<testcase classname="test/e.test.ts" name="y"><skipped/></testcase>'
        a = "AssertionError"
        assert got(vitest(a, "expected 1 to be 2", "test/e.test.ts:6:5", more=skipped)) == "PROVEN"
        assert got(vitest(a, "expected 1 to be 2", "same test/h.ts:1:4", "test/e.test.ts:6:5")) == "PROVEN"
        assert got(vitest("Error", "Snapshot `x 1` mismatched", "test/e.test.ts:6:5")) == "PROVEN"
        assert got(vitest(a, "expected 1 to be 2", "same test/h.ts:1:4", "test/e.test.ts:3:5")) == "FAILED_OTHER"  # beforeEach
        assert got(vitest(a, "1 == 2", "thr src/thr.ts:1:4", "test/e.test.ts:6:5")) == "FAILED_OTHER"  # product code asserts
        assert got(vitest(a, "expected 1 to be 2")) == "FAILED_OTHER"  # no frame, so no claim
        assert got(vitest("Error", "boom", "test/e.test.ts:6:5")) == "FAILED_OTHER"
        assert got(vitest("Error", "boom", "test/e.test.ts:6:5", name="test/e.test.ts", more=skipped)) == "FAILED_OTHER"  # beforeAll
        assert got(vitest("TypeError", "newFn is not a function", "test/e.test.ts:6:5")) == "NEW_CODE"
        assert got(vitest("TypeError", "(0 , newFn) is not a function", "test/e.test.ts:6:5")) == "NEW_CODE"
        assert got(vitest(a, "expected to throw bad but got newFn is not a function", "test/e.test.ts:6:5")) == "NEW_CODE"
        assert got(vitest("TypeError", "other is not a function", "test/e.test.ts:6:5")) == "FAILED_OTHER"
        load = lambda m: got(vitest("Error", m, "test/e.test.ts:1:1", name="test/e.test.ts"))
        assert load("Cannot find module '../src/newmod' imported from /x/test/e.test.ts") == "NEW_CODE"
        assert load("Cannot find module '../src/typo' imported from /x/test/e.test.ts") == "LOAD_ERROR"
        assert load("Transform failed with 1 error: [PARSE_ERROR]") == "LOAD_ERROR"
        assert load("no config") == "LOAD_ERROR"
        assert got(skipped) == "none" and got("") == "none"
        assert got('<testcase classname="t" name="a[1]"/><testcase classname="t" name="a[2]"/>') == "none"
        assert got('<testcase classname="t" name="a"/>' + skipped) == "pass"

        def pytest(message, text, tag="failure", test="test/test_e.py::test_a"):
            return got(f'<testcase classname="test.test_e" name="test_a"><{tag} message="{message}">{text}</{tag}></testcase>', test)
        assert pytest("assert 0", "\ntest/test_e.py:5: \n_ _ _\nE   assert 0\n\ntest/test_e.py:2: AssertionError") == "PROVEN"
        assert pytest("Failed: DID NOT RAISE ValueError", "E   Failed: DID NOT RAISE ValueError\n\ntest/test_e.py:5: Failed") == "PROVEN"
        assert pytest("assert 0", "E   assert 0\n\ntest/test_e.py:2: AssertionError") == "FAILED_OTHER"  # not from the test's body
        assert pytest("failed on setup with &quot;RuntimeError: x&quot;", "E   RuntimeError: x\n\ntest/test_e.py:2: RuntimeError",
                      "error") == "FAILED_OTHER"
        assert pytest("collection failure", "E   ModuleNotFoundError: No module named 'nope'", "error") == "LOAD_ERROR"
        assert pytest("collection failure", "E   ModuleNotFoundError: No module named 'src.newmod'", "error") == "NEW_CODE"
        assert pytest("ImportError: cannot import name 'nope' from 'mod'", "test/test_e.py:5: ImportError") == "LOAD_ERROR"
        assert pytest("AttributeError: 'NoneType' object has no attribute 'newFn'", "test/test_e.py:5: AttributeError") == "FAILED_OTHER"

        # node_modules becomes a real folder: caches stay out of the checkout, workspace packages use the export's code
        (d / "node_modules" / "@app").mkdir(parents=True), (d / "node_modules" / "lib").mkdir(), (d / "node_modules" / ".vite").mkdir()
        (d / "src" / "core").mkdir()
        (d / "node_modules" / "@app" / "core").symlink_to(d / "src" / "core")
        (d / ".gitignore").write_text("node_modules\n")
        with tempfile.TemporaryDirectory() as out:
            dest = Path(out).resolve() / "x"
            EX.export(d, base, dest)
            nm = dest / "node_modules"
            assert not nm.is_symlink() and (nm / "lib").resolve() == d / "node_modules" / "lib" and not (nm / ".vite").exists()
            assert os.readlink(nm / "@app" / "core") == str(dest / "src" / "core")


def newer_syntax():
    """Code that this Python can't parse is read with the repo's newer .venv Python, or reported as "cannot tell"."""
    import ticket as TK

    import examples as EX
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp).resolve()
        sh("git", "init", "-q", cwd=d)
        (d / ".gitignore").write_text(".venv/\n")
        (d / "tests").mkdir()
        new = "def first[T](x: T) -> T:\n    return x\n"  # Python 3.12
        (d / "app.py").write_text(new)
        (d / "bad.py").write_text("def (:\n")
        (d / "bad.ts").write_text("const a = 'x\n")
        (d / "plain.py").write_text("x = 1\n")
        (d / "tests" / "test_a.py").write_text(new + "\ndef test_a():\n    assert 0\n")
        clean = commit(d, "clean")
        clean = sh("git", "rev-parse", f"{clean}^{{tree}}", cwd=d).stdout.strip()

        def delta(edits):
            for name, text in edits.items():
                (d / name).write_text(text)
            unsure = []
            why = TK.trivial_delta(d, clean, TK.working_tree(d), unsure)
            sh("git", "checkout", "-q", "--", ".", cwd=d)
            return why, unsure

        # A file nobody can parse is "cannot tell" and names the file; a real change elsewhere is still a change.
        why, unsure = delta({"bad.py": "def  (:\n", "bad.ts": "const  a = 'x\n"})
        assert why is None and len(unsure) == 2, unsure
        assert unsure[0].startswith("bad.py: Python 3.") and "the repo has no .venv with a newer Python" in unsure[0], unsure
        assert unsure[1] == "bad.ts: the JS/TS scanner could not read it", unsure
        assert delta({"bad.py": "def  (:\n", "plain.py": "x = 2\n"}) == (None, [])

        if sys.version_info >= (3, 12):
            return  # this Python reads the 3.12 syntax itself
        newer = next((p for v in range(12, 20) if (p := shutil.which(f"python3.{v}"))
                      and subprocess.run([p, "-c", ""], check=False, capture_output=True).returncode == 0), None)
        assert newer or not os.environ.get("CI"), "CI must have a Python newer than 3.11 for this test"
        if not newer:
            print("newer_syntax: no Python 3.12 or newer on PATH, so the .venv cases did not run", file=sys.stderr)
            return
        reformatted = {"app.py": new.replace("return x", "return x  # note")}
        fails = SimpleNamespace(frames=[("tests/test_a.py", 5)])
        assert "the repo has no .venv" in delta(reformatted)[1][0]
        assert "| (could not parse" in tool("raises.py", str(d / "app.py"), cwd=d).stdout
        sh(newer, "-m", "venv", "--without-pip", str(d / ".venv"), cwd=d)
        assert delta(reformatted) == ("formatting/comments/imports/annotations", [])
        assert delta({"app.py": new.replace("return x", "return [x]")}) == (None, [])
        assert "bad.py: Python 3.11" in (got := delta({"bad.py": "def  (:\n"})[1][0]) and "failed too (SyntaxError" in got, got
        assert EX.in_test(fails, "tests/test_a.py::test_a", d, d)
        assert "could not parse" not in tool("raises.py", str(d / "app.py"), cwd=d).stdout


def main():
    example_commands()
    example_reports()
    newer_syntax()
    d = Path(tempfile.mkdtemp())
    repo = d / "work"
    (repo / ".venv" / "bin").mkdir(parents=True)
    os.symlink(sys.executable, repo / ".venv" / "bin" / "python")
    (repo / ".gitignore").write_text(".venv/\n")
    sh("git", "init", "-q", cwd=repo)
    sh("git", "remote", "add", "origin", "https://example.com/client/Demo-Repo.git", cwd=repo)

    # Version 1: one known failure, a matcher, a client.
    (repo / "report.py").write_text("print('FAILED tests/t.py::test_a - boom at 0x7f3a')\nraise SystemExit(1)\n")
    (repo / "match.py").write_text("def classify(s):\n    return 'num' if s.isdigit() else 'word'\n")
    (repo / "client.py").write_text(
        "class NotFound(Exception): pass\n"
        "def get(resp):\n"
        "    if resp.status == 404:\n        raise NotFound()\n"
        "    try:\n        return resp.json()\n"
        "    except ValueError:\n        return None\n")
    base = commit(repo, "v1")

    # Working copy: the known failure now has a new address, plus one new failure; matcher changed.
    (repo / "report.py").write_text(
        "print('FAILED tests/t.py::test_a - boom at 0x9c11')\nprint('FAILED tests/t.py::test_b - new')\nraise SystemExit(1)\n")
    (repo / "match.py").write_text("def classify(s):\n    return 'num' if s.strip().isdigit() else 'word'\n")
    cfg = d / "checks.toml"
    cfg.write_text('[demo-repo]\nunit = "{python} report.py"\n')

    # checks.py: test_a is BASELINE despite a different address, test_b is NEW.
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", base, "--config", str(cfg), cwd=repo, ok=False)
    assert out.returncode == 1, out.stdout
    assert "BASELINE: FAILED tests/t.py::test_a" in out.stdout, out.stdout
    assert "NEW: FAILED tests/t.py::test_b - new" in out.stdout, out.stdout
    assert "1 NEW FAILURE" in out.stdout, out.stdout
    rec = json.loads(Path(f"/tmp/{TICKET}/checks/demo-repo-result.json").read_text())
    assert rec["ok"] is False and rec["new_failures"] == 1 and len(rec["tree"]) == 40 and rec["partial"] is False, rec

    # checks.py --only: unknown check refuses; valid subset writes partial receipt without clobbering full receipt.
    out_empty = tool("checks.py", "run", "--ticket", TICKET, "--only", "nonexistent", "--config", str(cfg), cwd=repo, ok=False)
    assert out_empty.returncode != 0 and "matched no configured checks" in out_empty.stderr, out_empty.stderr
    tool("checks.py", "run", "--ticket", TICKET, "--only", "unit", "--base", base, "--config", str(cfg), cwd=repo, ok=False)
    prec = json.loads(Path(f"/tmp/{TICKET}/checks/demo-repo-partial-result.json").read_text())
    assert prec["partial"] is True, prec

    # checks.py .local.toml overlay: overrides keys inside an existing section, inherits others, adds new sections.
    ov_cfg = d / "overlay.toml"
    ov_local = d / "overlay.local.toml"
    ov_cfg.write_text('[demo-repo]\nlint = "echo base-lint"\nunit = "{python} report.py"\n')
    ov_local.write_text('[demo-repo]\nunit = "echo local-unit-ok"\n[extra-repo]\nlint = "echo extra"\n')
    out_ov = tool("checks.py", "run", "--ticket", TICKET, "--config", str(ov_cfg), cwd=repo)
    assert "lint: PASS" in out_ov.stdout and "unit: PASS" in out_ov.stdout and "local-unit-ok" in out_ov.stdout, out_ov.stdout

    # checks.py {tests}: only tests touching the change run; no touched tests means skipped.
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_text("")
    (repo / "pkg" / "util.py").write_text("X = 1\n")
    (repo / "pkg" / "other.py").write_text("Y = 1\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("from pkg import (\n    other,\n    util,\n)\n")
    (repo / "tests" / "test_b.py").write_text("import pkg.util\n")
    (repo / "tests" / "test_util.py").write_text("")
    (repo / "tests" / "test_c.py").write_text("from pkg import other\n")
    (repo / "runner.py").write_text("import sys\nprint('RAN', *sys.argv[1:])\n")
    scfg = d / "scoped.toml"
    scfg.write_text('[demo-repo]\ntest_root = "tests"\nunit = "{python} runner.py {tests}"\n')
    scoped_base = commit(repo, "scoped")
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    assert "SKIPPED" in out.stdout, out.stdout
    (repo / "pkg" / "util.py").write_text("X = 2\n")
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    log = Path(f"/tmp/{TICKET}/checks/head-unit.log").read_text()
    assert "Selected 3 test files" in out.stdout and "test_c" not in log, out.stdout + log
    assert all(t in log for t in ("tests/test_a.py", "tests/test_b.py", "tests/test_util.py")), log
    sh("git", "checkout", "-q", "pkg/util.py", cwd=repo)
    (repo / "tests" / "conftest.py").write_text("")
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    assert "Selected 4 test files" in out.stdout, out.stdout
    (repo / "tests" / "conftest.py").unlink()

    # checks.py: tsc, eslint (default format) and vitest failures get signatures, so baselines compare.
    import importlib.util
    spec = importlib.util.spec_from_file_location("checks", BIN / "checks.py")
    checks_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks_mod)
    # default_branch: origin/HEAD when it points at a branch that exists, else origin/main, else origin/master.
    db = Path(tempfile.mkdtemp())
    sh("git", "init", "-q", cwd=db)
    (db / "f").write_text("1\n")
    db_head = commit(db, "first")
    assert checks_mod.default_branch(db) == "origin/main"  # nothing to read: the old default
    sh("git", "update-ref", "refs/remotes/origin/master", db_head, cwd=db)
    assert checks_mod.default_branch(db) == "origin/master"
    sh("git", "update-ref", "refs/remotes/origin/main", db_head, cwd=db)
    assert checks_mod.default_branch(db) == "origin/main"
    sh("git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop", cwd=db)
    assert checks_mod.default_branch(db) == "origin/main"  # origin/HEAD points at a branch that is gone
    sh("git", "update-ref", "refs/remotes/origin/develop", db_head, cwd=db)
    assert checks_mod.default_branch(db) == "origin/develop"
    assert checks_mod.changed_files(db, None, python_only=False) == []  # merge-base with origin/develop
    shutil.rmtree(db)
    sel = Path(tempfile.mkdtemp())
    for f, body in {"tests/unit/api/test_routes.py": "from pkg.util import X\n", "tests/unit/test_other.py": "",
                    "src/pkg/util.py": "X = 1\n"}.items():
        (sel / f).parent.mkdir(parents=True, exist_ok=True); (sel / f).write_text(body)
    assert checks_mod.select_tests(sel, ["src/pkg/util.py"], "tests/unit") == ["tests/unit/api/test_routes.py"]
    assert len(checks_mod.select_tests(sel, ["tests/conftest.py"], "tests/unit")) == 2
    assert checks_mod.signatures("src/a.ts(12,5): error TS2322: Type x.\n\nsrc/b.tsx\n  3:1  error  Bad thing  no-any\n"
                                 "  4:1  warning  Meh  semi\n\nFAIL  src/a.test.ts > util > adds\n") == {
        "src/a.ts: TS2322: Type x.", "src/b.tsx: Bad thing [no-any]", "FAIL src/a.test.ts > util > adds"}
    for text, n in {"5 skipped in 0.01s\n": 5, "=== 1 failed, 2 passed, 3 skipped, 1 warning in 65.20s (0:01:05) ===\n": 3,
                    "OK (skipped=2)\n": 2, "FAILED (failures=1, skipped=4)\n": 4,
                    " Test Files  1 skipped (1)\n      Tests  3 passed | 2 skipped (5)\n   Duration  1s\n": 2,
                    "\x1b[2m      Tests \x1b[22m \x1b[33m2 skipped\x1b[39m (2)\n": 2,
                    "Tests:       1 skipped, 2 passed, 3 total\n": 1, "# pass 1\n# skipped 6\n": 6,
                    "4 passed in 0.10s\n": 0, "# skipped 0\n": 0, "INFO: 7 skipped rows in 2 files\n": 0}.items():
        assert checks_mod.skipped_tests(text) == n, (text, checks_mod.skipped_tests(text))
    (sel / "m.toml").write_text('[a]\nx = 1\ntags = ["one"]\n')
    (sel / "m.local.toml").write_text('[a]\nx = 2\ntags = ["one", "two"]\n[b]\ny = 3\n')
    assert checks_mod.load_toml(sel / "m.toml") == {"a": {"x": 2, "tags": ["one", "two"]}, "b": {"y": 3}}

    # checks.py: a repo whose commands don't use {python} needs no .venv.
    js = d / "js"
    js.mkdir()
    sh("git", "init", "-q", cwd=js)
    sh("git", "remote", "add", "origin", "https://example.com/client/Web-App.git", cwd=js)
    (js / "a.js").write_text("1\n")
    js_base = commit(js, "js")
    jcfg = d / "js.toml"
    jcfg.write_text('[web-app]\nlint = "echo lint ok"\nunit = "{python_free} echo RAN {changed}"\n'.replace("{python_free} ", ""))
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", js_base, "--config", str(jcfg), cwd=js)
    assert "lint: PASS" in out.stdout and "unit: SKIPPED" in out.stdout and "RESULT: OK" in out.stdout, out.stdout
    # {changed} lists changed files; the base run sees the checkout's node_modules.
    (js / "node_modules").mkdir()
    (js / ".gitignore").write_text("node_modules/\n")
    (js / "a.js").write_text("2\n")
    (js / "b.js").write_text("new\n")
    jcfg.write_text('[web-app]\nunit = "ls node_modules {changed}"\n')
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", js_base, "--config", str(jcfg), cwd=js)
    assert "unit: PASS" in out.stdout and "RESULT: OK" in out.stdout, out.stdout
    base_log = Path(f"/tmp/{TICKET}/checks/base-{js_base[:12]}-unit.log").read_text()
    assert "a.js" in base_log and "b.js" not in base_log, base_log  # b.js doesn't exist on the base

    # checks.py: a check whose tests all skipped still passes, but the output and the receipt say so.
    jcfg.write_text('[web-app]\nlint = "echo ok"\nunit = "echo 5 skipped in 0.01s"\n')
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", js_base, "--config", str(jcfg), cwd=js)
    assert "unit: PASS" in out.stdout and "WARNING: 5 test(s) skipped" in out.stdout, out.stdout
    rec = json.loads(Path(f"/tmp/{TICKET}/checks/web-app-result.json").read_text())
    assert rec["ok"] is True and rec["skipped_tests"] == {"unit": 5}, rec

    # round.py: save round 1, change, save round 2 -> repair diff; verify detects drift.
    checks = lambda: tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    out = tool("round.py", "save", "--ticket", TICKET, "--round", "1", "--base", base, cwd=repo, ok=False)
    assert out.returncode and "other code" in out.stderr, out.stderr  # receipt predates removing conftest.py
    checks()
    tool("round.py", "save", "--ticket", TICKET, "--round", "1", "--base", base, cwd=repo)
    (repo / "extra.py").write_text("X = 1  # noqa: F401\n")  # untracked file counts
    checks()
    assert tool("round.py", "save", "--ticket", TICKET, "--round", "2", cwd=repo, ok=False).returncode  # round 1 unlogged
    tool("outcomes.py", "add", "--ticket", TICKET, "--round", "1", "--status", "FINDINGS", cwd=repo)
    tool("round.py", "save", "--ticket", TICKET, "--round", "2", cwd=repo)
    assert Path(f"/tmp/{TICKET}/demo-repo.origin").read_text().strip().endswith("client/Demo-Repo.git")
    diff2 = Path(f"/tmp/{TICKET}/demo-repo-round-2.diff").read_text()
    assert "extra.py" in diff2 and "match.py" not in diff2, diff2
    assert "match.py" in Path(f"/tmp/{TICKET}/demo-repo-baseline.diff").read_text()
    notes = Path(f"/tmp/{TICKET}/demo-repo-integrity.md").read_text()
    assert "`extra.py:1`: added `# noqa`" in notes, notes

    # round.integrity: added skips/suppressions with new-side lines, removed tests with base lines, deleted test files.
    sys.path.insert(0, str(BIN))
    from round import integrity
    diff = ("diff --git a/tests/test_x.py b/tests/test_x.py\n--- a/tests/test_x.py\n+++ b/tests/test_x.py\n"
            "@@ -3,3 +3,3 @@\n ctx\n-def test_old():\n+@pytest.mark.skip(reason='later')\n x = 1  # fine\n"
            "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1 +1,2 @@\n a\n+// @ts-ignore\n"
            "diff --git a/src/b.py b/src/b.py\n--- a/src/b.py\n+++ b/src/b.py\n@@ -9 +9 @@\n-def test_not_a_test(): pass\n+y = 2\n"
            "diff --git a/web/c.spec.ts b/web/c.spec.ts\ndeleted file mode 100644\n--- a/web/c.spec.ts\n+++ /dev/null\n")
    got = integrity(diff)
    assert got == ["- `tests/test_x.py:4` (base): removed `def test_old():`",
                   "- `tests/test_x.py:4`: added `@pytest.mark.skip`",
                   "- `src/a.ts:2`: added `@ts-ignore`",
                   "- `web/c.spec.ts`: test file deleted"], got
    assert tool("round.py", "verify", "--ticket", TICKET, "--round", "2", cwd=repo).returncode == 0
    (repo / "extra.py").write_text("X = 2\n")
    assert tool("round.py", "verify", "--ticket", TICKET, "--round", "2", cwd=repo, ok=False).returncode == 1

    # outcomes.py: rejects a legacy label and a round number already logged, appends a valid row with the repo name.
    assert tool("outcomes.py", "add", "--ticket", TICKET, "--round", "2", "--status", "NOT_CLEAN", cwd=repo, ok=False).returncode
    dup = tool("outcomes.py", "add", "--ticket", TICKET, "--round", "1", "--status", "CLEAN", cwd=repo, ok=False)
    assert dup.returncode and "is round 2" in dup.stderr, dup.stderr
    tool("outcomes.py", "add", "--ticket", TICKET, "--round", "2", "--status", "FINDINGS", "--blocking", "2", cwd=repo)
    row = Path(f"/tmp/{TICKET}/outcomes.csv").read_text().strip().splitlines()[-1].split(",")
    assert row[1:4] == [TICKET, "demo-repo", "2"] and row[5] == "2" and row[10] == "FINDINGS", row
    assert re.fullmatch(r"[0-9a-f]{8}", row[14]), row  # workflow version
    assert tool("outcomes.py", "add", "--ticket", TICKET, "--round", "human", "--status", "APPROVED", cwd=repo, ok=False).returncode
    human = ("outcomes.py", "add", "--ticket", TICKET, "--round", "human", "--status", "APPROVED",
             "--human-changes", "1", "--human-bugs", "0", "--change", "Bug: retry drops the last page")
    assert tool(*human, cwd=repo, ok=False).returncode  # --pr-lines is required on a human row
    # One --change per requested change, each "<category>: <text>".
    assert "2 --change" in tool(*human, "--change", "naming: x", "--pr-lines", "240", cwd=repo, ok=False).stderr
    assert tool(*human[:-2], "--change", "no category", "--pr-lines", "240", cwd=repo, ok=False).returncode
    tool(*human, "--pr-lines", "240", cwd=repo)
    row = Path(f"/tmp/{TICKET}/outcomes.csv").read_text().strip().splitlines()[-1].split(",")
    assert len(row) == 15 and row[11:14] == ["1", "0", "240"], row
    asked = Path(f"/tmp/{TICKET}/human-changes.csv").read_text().strip().splitlines()
    assert len(asked) == 1 and asked[0].split(",")[1:] == [TICKET, "demo-repo", "bug", "retry drops the last page"], asked
    # A human row for an archived ticket whose /tmp folder is gone keeps the archived round rows.
    gone, home = f"{TICKET}-gone", d / "home"
    shutil.rmtree(f"/tmp/{gone}", ignore_errors=True)
    (home / ".ratified" / "clients" / "c" / "tickets" / gone).mkdir(parents=True)
    (home / ".ratified" / "clients" / "c" / "tickets" / gone / "outcomes.csv").write_text(f"2026-11-01,{gone},demo-repo,1,,,,,,,CLEAN,,,,\n")
    (home / ".ratified" / "clients" / "c" / "tickets" / gone / "human-changes.csv").write_text(f"2026-11-01,{gone},demo-repo,docs,old\n")
    add = [sys.executable, "-I", str(BIN / "outcomes.py"), "add", "--ticket", gone, *human[4:], "--pr-lines", "9"]
    assert subprocess.run(add, cwd=repo, check=False, capture_output=True, env={**os.environ, "HOME": str(home)}).returncode == 0
    assert [r.split(",")[3] for r in Path(f"/tmp/{gone}/outcomes.csv").read_text().splitlines()] == ["1", "human"]
    assert [r.split(",")[3] for r in Path(f"/tmp/{gone}/human-changes.csv").read_text().splitlines()] == ["docs", "bug"]
    shutil.rmtree(f"/tmp/{gone}")

    # corpus-diff.py: only " 7" changes between base and the working copy.
    corpus = d / "corpus.json"
    corpus.write_text('["7", " 7", "x"]')
    out = tool("corpus-diff.py", "--func", "match:classify", "--corpus", str(corpus), "--a", base, cwd=repo, ok=False)
    assert out.returncode == 1 and "1 of 3 inputs changed" in out.stdout, out.stdout
    assert '| 1 | " 7" | "word" | "num" |' in out.stdout, out.stdout
    # Without --a, the base is the merge-base with the origin's default branch, read from origin/HEAD.
    sh("git", "update-ref", "refs/remotes/origin/develop", base, cwd=repo)
    sh("git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop", cwd=repo)
    out = tool("corpus-diff.py", "--func", "match:classify", "--corpus", str(corpus), cwd=repo, ok=False)
    assert out.returncode == 1 and f"1 of 3 inputs changed ({base[:12]} -> " in out.stdout, out.stdout
    sh("git", "symbolic-ref", "--delete", "refs/remotes/origin/HEAD", cwd=repo)
    sh("git", "update-ref", "-d", "refs/remotes/origin/develop", cwd=repo)

    # raises.py: raise, swallowed handler and status code all show up.
    out = tool("raises.py", str(repo / "client.py"), cwd=repo).stdout
    assert "NotFound" in out and "ValueError → swallowed" in out and "| 404 |" in out, out

    # ticket.py: ready fails on a stale receipt, passes once checks and the round match; recurring findings warn.
    led = Path(f"/tmp/{TICKET}/demo-repo-review-ledger.md")
    led.write_text("## Round 1\n- **F7 Blocking** x\n- **F8 Should-fix** y\n## Round 2\n- **F7 Blocking** again\n"
                   "- F8 fixed\n## Round 3\n- **F7 Blocking** still\n")
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
    assert out.returncode == 1 and "older code" in out.stdout and "F7 (rounds 1, 2, 3)" in out.stdout, out.stdout
    tool("checks.py", "run", "--ticket", TICKET, "--base", base, "--config", str(scfg), cwd=repo)
    tool("round.py", "save", "--ticket", TICKET, "--round", "3", cwd=repo)
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
    assert out.returncode == 1 and "failure-modes.md" in out.stdout, out.stdout
    Path(f"/tmp/{TICKET}/demo-repo-failure-modes.md").write_text("- input x: malformed -> skip and log; test_x\n")
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo)
    assert "READY" in out.stdout, out.stdout
    # recurring: one file cited by Blocking lines in two rounds in a row repeats, whatever the IDs;
    # a "Repeat r<n>:" decision clears it only with a dated user approval.
    sys.path.insert(0, str(BIN))
    import ticket as TK
    rep = Path(tempfile.mkdtemp())
    (rep / "x-review-ledger.md").write_text("## Round 1\n| N1 | Blocking | orderForm.ts:559 | a |\n"
                                           "## Round 2\n- M1 Blocking (orderForm.ts:12, other.ts:3)\n## Round 3\n- R1 Should-fix y\n")
    assert TK.recurring(rep) == ["orderForm.ts (findings in rounds 1 and 2)"], TK.recurring(rep)
    (rep / "y-review-ledger.md").write_text("## Round 1\n- **S1 Should-fix** (form.ts:5) a\n"
                                           "## Round 2\n- **S2 Should-fix** (form.ts:9) b\n- triage: S3 drop (blocking -> dropped): x (form.ts:9)\n")
    assert TK.recurring(rep) == ["orderForm.ts (findings in rounds 1 and 2)"], TK.recurring(rep)  # Should-fix and triage don't repeat
    (rep / "y-review-ledger.md").unlink()
    for unapproved in ("Repeat r2: redesign. Decided by orchestrator (user unavailable)\n",
                       "Repeat r2: redesign. Not approved by user 2026-12-20\n"):
        (rep / "decisions.md").write_text(unapproved)
        assert TK.recurring(rep) == ["orderForm.ts (findings in rounds 1 and 2)"], unapproved
    (rep / "decisions.md").write_text("Repeat r2: user chose a new helper. Approved by user 2026-12-20\n")
    assert TK.recurring(rep) == [], TK.recurring(rep)
    assert TK.approved_lines("Round cap 12: not approved by user 2026-12-02\nRound cap 11: Approved by user 2026-12-02\n",
                             "Round cap ") == [11]
    assert TK.open_findings("## Round 1\n- **F1 Blocking** bad\n- **F2 Should-fix** meh\n"
                            "## Round 2\nClosed: F1, F2\n") == []
    assert TK.open_findings("## Round 1\n- **F1 Blocking** the fixed price is stale\n") == [("F1", "Blocking")]
    rf = rep / "checks"
    rf.mkdir()
    (rf / "app-result.json").write_text(json.dumps({"tree": "abc", "ok": False, "tree_drifted": True}))
    assert "changed during checks.py" in TK.receipt_state(rep, "app", "abc")
    # ready: a round past the cap blocks until decisions.md raises the cap with the user's approval.
    scratch = Path(f"/tmp/{TICKET}")
    past = scratch / "demo-repo-round-11.tree"
    past.write_text((scratch / "demo-repo-round-3.tree").read_text())
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
    assert out.returncode == 1 and "past the round cap of 10" in out.stdout, out.stdout
    (scratch / "decisions.md").write_text("D1 x\nRound cap 12: Approved by user 2026-12-02\n")
    assert "READY" in tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo).stdout
    past.unlink()
    # ready: a human CHANGES_REQUESTED review on the PR needs its outcomes row (bot reviews don't count).
    fake = d / "fakebin"
    fake.mkdir()
    (fake / "gh").write_text("#!/bin/sh\necho '" + json.dumps({"number": 7, "reviews": [
        {"state": "CHANGES_REQUESTED", "author": {"login": "alice"}},
        {"state": "CHANGES_REQUESTED", "author": {"login": "lint[bot]"}}, {"state": "APPROVED"}]}) + "'\n")
    (fake / "gh").chmod(0o755)
    path = os.environ["PATH"]
    os.environ["PATH"] = f"{fake}:{path}"
    try:
        out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
        assert out.returncode == 1 and "PR #7 has 1 human CHANGES_REQUESTED" in out.stdout, out.stdout
        tool("outcomes.py", "add", "--ticket", TICKET, "--round", "human", "--status", "CHANGES_REQUESTED",
             "--human-changes", "3", "--human-bugs", "1", "--pr-lines", "90",
             "--change", "bug: a", "--change", "test: b", "--change", "naming: c", cwd=repo)
        assert "READY" in tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo).stdout
    finally:
        os.environ["PATH"] = path
    assert tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), "--final", cwd=repo, ok=False).returncode
    out = tool("ticket.py", "status", "--ticket", TICKET, "--repo", str(repo), cwd=repo).stdout
    assert "open findings: F7 (Blocking)" in out and "rounds with no outcomes row: 3" in out, out

    # review-gate.py hook: a review brief is blocked until ticket.py ready passes; full pytest is blocked.
    gbin = Path(tempfile.mkdtemp()) / "bin"  # a copy with a fixed gates.toml, so local edits to the shipped one can't change the test
    shutil.copytree(BIN, gbin, ignore=shutil.ignore_patterns("__pycache__", "*.local.toml"))
    (gbin / "gates.toml").write_text('review_skills = ["review-loop"]\n')

    def hook(tool_name, tool_input):
        p = subprocess.run([sys.executable, "-I", str(gbin / "review-gate.py")], check=False, cwd=repo, capture_output=True, text=True,
                           input=json.dumps({"tool_name": tool_name, "tool_input": tool_input, "cwd": str(repo)}))
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if p.stdout.strip() else None
    brief = f"Run $review-loop, round 4.\nTicket: {TICKET}\nCheckout: {repo}\n"
    send = lambda text: f"orca orchestration send --to dispatch:x --subject s --body {shlex.quote(text)}"
    assert hook("mcp__t3-code__delegate_task", {"task": brief}) is None  # ready
    assert hook("Bash", {"command": send(brief)}) is None
    assert "real-run.md" in hook("mcp__t3-code__delegate_task", {"task": brief + "Final: yes\n"})
    assert "real-run.md" in hook("Bash", {"command": send(brief + "Final: yes\n")})
    (repo / "extra.py").write_text("X = 3\n")
    assert "not ready" in hook("mcp__t3-code__t3_thread_send", {"message": brief})
    assert "not ready" in hook("Bash", {"command": send(brief)})
    assert "Checkout:" in hook("mcp__t3-code__delegate_task", {"task": "Run review-loop round 4"})
    assert "Checkout:" in hook("Bash", {"command": send("Run review-loop round 4")})
    assert hook("mcp__t3-code__t3_thread_send", {"message": "Repair F7, then run checks.py"}) is None
    assert hook("Bash", {"command": send("Repair F7, then run checks.py")}) is None
    assert "Test gate" in hook("Bash", {"command": "cd tests && .venv/bin/python -m pytest -q -n 4 ."})
    assert "Test gate" in hook("exec_command", {"cmd": ["bash", "-lc", f"pytest {repo}/tests"]})  # Codex shape
    assert hook("Bash", {"command": "pytest tests/test_a.py"}) is None

    # usage.py: Codex keeps its last total (fresh = input - cached); Claude counts each response once.
    home = d / "home"
    cx = home / ".codex" / "sessions" / "2026" / "12" / "01"
    cl = home / ".claude" / "projects" / "-w-abc-12"
    cx.mkdir(parents=True)
    cl.mkdir(parents=True)
    tc = lambda i, c, o: json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
        "input_tokens": i, "cached_input_tokens": c, "output_tokens": o, "reasoning_output_tokens": 5}}}})
    (cx / "rollout-x.jsonl").write_text("\n".join([
        json.dumps({"type": "session_meta", "timestamp": "2026-12-01T00:00:00Z", "payload": {"cwd": "/w/abc-12-fix"}}),
        tc(100, 60, 10), tc(400, 300, 30)]) + "\n")
    msg = lambda mid, rid: json.dumps({"type": "assistant", "cwd": "/w/abc-12-fix", "timestamp": "2026-12-01T01:00:00Z",
                                       "requestId": rid, "message": {"id": mid, "usage": {
                                           "input_tokens": 2, "cache_creation_input_tokens": 50,
                                           "cache_read_input_tokens": 1000, "output_tokens": 7}}})
    (cl / "s.jsonl").write_text("\n".join([msg("m1", "r1"), msg("m1", "r1"), msg("m2", "r2")]) + "\n")
    p = subprocess.run([sys.executable, "-I", str(BIN / "usage.py"), "--ticket", "ABC-12", "--csv"],
                       check=False, capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert p.returncode == 0, p.stderr
    assert "/w/abc-12-fix,claude,2026-12-01,1,4,100,2000,14,0" in p.stdout, p.stdout
    assert "/w/abc-12-fix,codex,2026-12-01,1,100,0,300,30,5" in p.stdout, p.stdout
    # --save keeps the larger row: a rerun after the Claude transcript is deleted loses nothing.
    out = d / "usage.csv"
    save = lambda: subprocess.run([sys.executable, "-I", str(BIN / "usage.py"), "--ticket", "abc-12", "--save", "--out", str(out)],
                                  check=False, capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert save().returncode == 0
    (cl / "s.jsonl").write_text(msg("m1", "r1") + "\n")
    (cl / "t.jsonl").write_text(msg("m3", "r3") + "\n")  # now 2 sessions with less use: replaces the row
    save()
    rows = out.read_text().splitlines()
    assert rows[0] == "ticket,checkout,provider,first_day,sessions,fresh,cache_write,cache_read,output,reasoning", rows
    assert "ABC-12,/w/abc-12-fix,claude,2026-12-01,2,4,100,2000,14,0" in rows and len(rows) == 3, rows
    (cl / "t.jsonl").unlink()
    save()
    assert "ABC-12,/w/abc-12-fix,claude,2026-12-01,2,4,100,2000,14,0" in out.read_text().splitlines()  # fewer sessions: kept
    # usage.py --by-role classifies sessions
    p_role = subprocess.run([sys.executable, "-I", str(BIN / "usage.py"), "--ticket", "ABC-12", "--by-role", "--csv"],
                            check=False, capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert p_role.returncode == 0 and "checkout,role,provider,first_day" in p_role.stdout and ",reviewer,codex," in p_role.stdout, p_role.stdout

    # trivial_delta: safe non-behavioral prod edits + <=15 test/doc lines pass; runtime/schema/integrity edits fail.
    sys.path.insert(0, str(BIN))
    import ticket as TK
    td_repo = d / "trivial"
    td_repo.mkdir()
    sh("git", "init", "-q", cwd=td_repo)
    (td_repo / "app.py").write_text(
        "from typing import Any\nimport sys\nimport os\n\n"
        "class Model:\n    age: int = 1\n\n"
        "@route\ndef endpoint(x: int) -> int:\n    return x\n\n"
        "def helper(x: str | None):\n    y = [1, 2]\n    return x or str(y)\n\n"
        "def page(limit: int = 10):\n    return limit\n")
    (td_repo / "tests").mkdir()
    (td_repo / "tests" / "test_app.py").write_text(
        "def test_ok():\n    a, b = [x for x in (1, 2)]\n    assert a == 1\n")
    (td_repo / "README.md").write_text("# Doc\nline 1\n")
    (td_repo / "ui.ts").write_text(
        'import { b } from "./b";\nimport { a } from "./a";\n'
        'export const x = 1;\nexport const sep = ", ";\nexport class C {\n  #retries = 3;\n}\n'
        'export function f(a, b) {\n  return a - -b;\n}\nexport const re = /a b/g;\nexport const t = `x ${sep} y`;\n')
    (td_repo / "style.css").write_text("#a {}\n")
    (td_repo / "requirements.txt").write_text("fastapi==0.115.0\n")
    (td_repo / "cfg.yaml").write_text("retries: 3\n")
    commit(td_repo, "clean")
    clean_tree = TK.working_tree(td_repo)

    def reset_td():
        sh("git", "checkout", "-q", "--", ".", cwd=td_repo)
        sh("git", "clean", "-fdq", cwd=td_repo)

    # Prod formatting, comment, docstring, import order, typing import removal, undecorated return & local annotations pass
    (td_repo / "app.py").write_text(
        '"""Module doc."""\nimport os\nimport sys\n\n'
        "class Model:\n    age: int = 1\n\n"
        "@route\ndef endpoint(x: int) -> int:\n    return x\n\n"
        "def helper(x: str | None) -> str:\n    # lint fix\n    y: list[int] = [1, 2]\n    return x or str(y)\n\n"
        "def page(limit: int = 10):\n    return limit\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()

    # Prod runtime logic edit fails
    (td_repo / "app.py").write_text((td_repo / "app.py").read_text().replace("return x or str(y)", "return str(y)"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Prod class-body AnnAssign (Pydantic/dataclass schema) fails
    (td_repo / "app.py").write_text((td_repo / "app.py").read_text().replace("age: int = 1", "age: str = 1"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Decorated function annotation (FastAPI route) fails
    (td_repo / "app.py").write_text((td_repo / "app.py").read_text().replace("def endpoint(x: int)", "def endpoint(x: str)"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Adding `from __future__ import annotations` fails (changes runtime annotation evaluation)
    (td_repo / "app.py").write_text("from __future__ import annotations\n" + (td_repo / "app.py").read_text())
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Adding a type-ignore or lint suppression fails integrity check even in tests
    (td_repo / "tests" / "test_app.py").write_text(
        (td_repo / "tests" / "test_app.py").read_text().replace("assert a == 1", "assert a == 1  # type: ignore"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Tiny test fix (ruff genexpr + mypy assert is not None) passes
    (td_repo / "tests" / "test_app.py").write_text(
        "def test_ok():\n    a, b = (x for x in (1, 2))\n    assert a is not None\n    assert a == 1\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "3 test/doc lines"
    reset_td()

    # Test edit over 15 changed lines fails; deleted test fails; new file fails
    (td_repo / "tests" / "test_app.py").write_text(
        (td_repo / "tests" / "test_app.py").read_text() + "".join(f"    assert {i} == {i}\n" for i in range(16)))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()
    (td_repo / "tests" / "test_app.py").write_text("x = 1\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()
    (td_repo / "new.py").write_text("x = 1\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # TS reformatting passes: whitespace, line breaks and comments outside strings, regexes and template text
    (td_repo / "ui.ts").write_text((td_repo / "ui.ts").read_text()
                                   .replace("export class C {\n  #retries = 3;\n}", "export class C { #retries = 3; }")
                                   .replace("return a - -b;", "return a - -b; /* note */")
                                   .replace("t = `x ${sep} y`", "t =\n  `x ${ sep } y`"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()

    # TS // comment-only and YAML # comment-only edits pass; TS logic edit fails
    (td_repo / "ui.ts").write_text("// note\n" + (td_repo / "ui.ts").read_text())
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()
    (td_repo / "ui.ts").write_text((td_repo / "ui.ts").read_text().replace("export const x = 1;", "export const x = 2;"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()
    (td_repo / "cfg.yaml").write_text("# note\n" + (td_repo / "cfg.yaml").read_text())
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()

    # Behavior changes that must not pass as trivial
    for label, rel, old, new in [
        ("ts string whitespace", "ui.ts", 'sep = ", "', 'sep = ","'),
        ("ts private field", "ui.ts", "#retries = 3", "#retries = 0"),
        ("ts return line break", "ui.ts", "return a - -b;", "return\n  a - -b;"),
        ("ts minus minus", "ui.ts", "a - -b", "a--b"),
        ("ts regex whitespace", "ui.ts", "/a b/g", "/ab/g"),
        ("ts template whitespace", "ui.ts", "`x ${sep} y`", "`x ${sep}y`"),
        ("css id selector", "style.css", "#a {}", "#b {}"),
        ("yaml slash comment", "cfg.yaml", "retries: 3\n", "// note\nretries: 3\n"),
        ("requirements.txt", "requirements.txt", "fastapi==0.115.0\n", "fastapi==0.110.0\nevil==1.0\n"),
        ("undecorated param annotation", "app.py", "def page(limit: int = 10):", "def page(limit: str = 10):"),
    ]:
        p = td_repo / rel
        before = p.read_text()
        after = before.replace(old, new, 1)
        assert after != before, label
        p.write_text(after)
        assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None, label
        reset_td()

    # Small doc edit passes
    (td_repo / "README.md").write_text("# Doc\nline 1\nline 2\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "1 test/doc line"
    reset_td()

    shutil.rmtree(d)
    shutil.rmtree(f"/tmp/{TICKET}", ignore_errors=True)


if __name__ == "__main__":
    with ThreadPoolExecutor() as pool:  # both spend their time in child processes
        jobs = [pool.submit(main), pool.submit(example_proofs)]
    for job in jobs:
        job.result()
    print("ok")

#!/usr/bin/env python3
"""Prove that the test for each ticket example fails without the change.

  python3 -I examples.py prove --ticket T [--repo PATH]

Examples live in the "Examples" section of /tmp/<ticket>/spec.md, or of design.md when there is no spec.md:
  - E1: <input or starting state> -> <expected result>. Ticket: "<sentence>"
  - E2 [app/schema]: <start> -> <expected>. Ask 1. Exempt: <why no test can fail on the base>
The [repo], [repo/slice] or [slice] tag is needed only when the ticket has several repos or slices.
A pure refactor writes one line instead: Examples: none. Exempt: <reason>
An exemption counts once it is approved: "Exempt E2, E3: OK" in plan-review.md, or, without a spec.md,
"- Exempt E2, E3: Approved by user <date>" in decisions.md ("Exempt all:" for the whole ticket).

The builder maps each example to one test in /tmp/<ticket>/<repo>-example-tests.md:
  - E1: tests/test_x.py::test_name        (vitest: src/x.test.ts > describe > test name)

prove exports the base commit and the working tree (tracked, uncommitted and untracked files, not git-ignored
ones) to temporary folders, copies the changed test files and test helpers onto the base, and runs each mapped
test in both. It changes no file in the checkout; like checks.py, it adds git objects. Results go to /tmp/<ticket>/checks/<repo>-examples.json:
  PROVEN          an assertion in the test fails on the base, and the test passes now
  NEW_CODE        the base lacks a name or module this change adds, so the test could not run there; not proof
  FAILED_OTHER    the test fails on the base for another reason, such as a thrown error or a hook; not proof
  EXEMPT          an exempt example's test passes now
  PASSES_ON_BASE, FAILS_NOW, LOAD_ERROR, NOT_RUN    refused: ticket.py ready blocks the round
A result is reused until the base, the test files, the test command or the example line changes.

The command is `one_test` in checks.toml. Without that line, it is worked out from the repo's check commands when one of
them starts pytest, vitest or unittest directly, and prove prints it. Exit 0 when every example that is due has an
accepted result.
PROVEN means the test detects the change. It does not mean that the example is right.

shortcut: failures are read from messages and stack frames, not from a parser per language. An assertion it
cannot place inside the test is FAILED_OTHER, never PROVEN. vitest 3 gives no frames for a failed
`await expect(...).resolves`, so that is FAILED_OTHER there and PROVEN on vitest 5.
"""
import argparse
import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import checks as C
import round as R
import ticket as T

TIMEOUT = 600  # seconds for one test run
# Test files and their helpers: the only files copied onto the base.
SUPPORT = re.compile(R.TEST_PATH.pattern + r"|(^|/)(conftest\.py$|__(tests|mocks|snapshots|fixtures)__/|(e2e|testdata)/"
                     r"|(vitest|jest)[.-](setup|config)\.)")
ONE_TEST_HELP = """add one line under [{name}] in ~/.ratified/bin/checks.local.toml:
    pytest:   one_test = "{{python}} -m pytest -q -p no:cacheprovider {{test}} --junitxml={{report}}"
    vitest:   one_test = "npx vitest run {{file}} -t {{name}} --reporter=junit --outputFile={{report}}"
    unittest: one_test = "python3 {{bin}}/run_unittest.py {{test}} {{report}}"
    a runner that can't write JUnit XML: one_test_opt_out = "<reason>" (reviewers are then told nothing was proven)"""
# A check command that starts a runner directly: how the repo launches it, then the runner. Anything else is no match:
# a wrapper (npm test, make test), an unknown option, or a tool that finds its environment by the folder (poetry run).
PY = r"(?:\{python\}|python[\d.]*)(?: -[Bu])*"
UV = r"(?:uv run (?>--(?:extra|group|only-group|package|python|with) \S+ |-\S+ )*+)?"
RUNNERS = [(re.compile(rf"({head})(?= |$)"), line) for head, line in (
    (rf"{UV}(?:{PY} -m )?pytest", "{0} -q -p no:cacheprovider {{test}} --junitxml={{report}}"),
    (rf"({UV}{PY}) -m unittest", "{1} {{bin}}/run_unittest.py {{test}} {{report}}"),
    (r"(?:(?:npx(?: --no-install)?|pnpm(?: exec)?|yarn(?: run)?|bunx) )?vitest",  # npx runs the same local vitest
     "npx vitest run {{file}} -t {{name}} --reporter=junit --outputFile={{report}}"))]
ADVICE = {
    "PASSES_ON_BASE": "the test passes without the change, so it can't detect it; make it check the expected result, "
                      "or get an exemption approved when the behaviour must stay the same",
    "FAILS_NOW": "the test fails in a clean copy of the current code (no .git and no git-ignored files there)",
    "LOAD_ERROR": "the base run stopped on a setup, import or syntax error this change doesn't explain, so it proves nothing",
    "NOT_RUN": "the command must run exactly this one test and write a JUnit report; check the mapped ID and one_test",
}


# Examples, tags and exemptions

def source(folder):
    spec = folder / "spec.md"
    return spec if spec.exists() else folder / "design.md"


def parse(folder):
    """([example], reason the whole ticket is exempt or None) from the Examples section."""
    f = source(folder)
    text = f.read_text(errors="ignore") if f.exists() else ""
    whole = re.search(r"^\W*(?:Examples\W+)?none\b\W*Exempt:\s*(\S.*)$", text, re.MULTILINE | re.IGNORECASE)
    section, out = 0, []  # section: the heading level of Examples, 0 outside it
    for line in text.splitlines():
        if m := re.match(r"\s*(#*)\s*\**Examples\b", line, re.IGNORECASE):
            section = len(m[1]) or 6
        elif section and (m := re.match(r"#+", line)) and len(m[0]) <= section:
            section = 0
        elif section and (m := re.match(r"\s*(?:[-*]\s+)?\**(E\d+)\**\s*(?:\[([^\]]*)\])?\**\s*:\**\s*(.*)$", line)):
            out.append(SimpleNamespace(id=m[1], tag=(m[2] or "").strip(), text=m[3].strip()))
        elif section and out and re.match(r"\s+[^\s*-]", line):  # a wrapped line belongs to the example above it
            out[-1].text += " " + line.strip()
    for e in out:
        m = re.search(r"\bExempt:\s*(.*)$", e.text)
        e.exempt = m[1].strip() if m else None
    return out, whole[1].strip() if whole else None


def malformed(e):
    if not re.search(r"\S\s*(->|→)\s*\S", e.text):
        return f"{e.id} needs '<start> -> <expected result>'"
    if not re.search(r"\bTicket:\s*[\"“'‘`]|\b(Ask|D) ?\d+\b", e.text):
        return f"{e.id} names no source: add Ticket: \"<sentence>\", or the answered 'Ask <n>'"
    return f"{e.id} has an empty Exempt reason" if e.exempt == "" else None


def approved(folder):
    """Exempt IDs with an approval: the plan review's OK, or the user's own; 'ALL' covers every one."""
    ids, files = set(), [("decisions.md", T.APPROVED)]
    if (folder / "spec.md").exists():  # a small ticket has no plan review, so the user approves there
        files.append(("plan-review.md", re.compile(r"^\W*OK\b")))
    for f, ok in files:
        if (folder / f).exists():
            for who, rest in re.findall(r"^\W*Exempt\s+([^:\n]+):(.*)$", (folder / f).read_text(), re.MULTILINE | re.IGNORECASE):
                if ok.search(rest):
                    ids |= {x.upper() for x in re.findall(r"\b(?:E\d+|all)\b", who, re.IGNORECASE)}
    return ids


def state(folder):
    f = folder / "pipeline.json"
    return json.loads(f.read_text()) if f.exists() else {}


def enforced(folder, s):
    """Tickets that started before examples existed carry no flag: they skip the gate unless they have examples."""
    if s.get("examples"):
        return True
    found, whole = parse(folder)
    return bool(whole) or any(not malformed(e) for e in found)


def place(e, s, repo=None):
    """(checkout, slice or None) an example belongs to, or None when its tag names neither."""
    repos = s.get("repos") or [repo]
    head, _, sl = e.tag.lower().partition("/")
    for r in repos:
        slices = {x.lower(): x for x in (s.get("slices") or {}).get(r) or []}
        if (head == T.repo_name(r) or (not head and len(repos) == 1)) and (not sl or sl in slices):
            return r, slices.get(sl)
        if len(repos) == 1 and not sl and head in slices:
            return r, slices[head]
    return None


def plan_problems(folder, s, repo=None):
    """What is wrong with the examples themselves, before any test exists."""
    if not enforced(folder, s):
        return []
    found, whole = parse(folder)
    f, ok, out = source(folder).name, approved(folder), []
    how = ("'Exempt <IDs>: OK' in plan-review.md" if f == "spec.md" else "") or "'- Exempt <IDs>: Approved by user <date>' in decisions.md"
    if whole and not found:
        return [] if "ALL" in ok else [f"the whole-ticket exemption is not approved: it needs {how.replace('<IDs>', 'all')}"]
    if not found:
        return [(f"no examples in {f}: add an Examples section with one line per behaviour the ticket asks for, "
                 "'- E1: <start> -> <expected result>. Ticket: \"<sentence>\"', or 'Examples: none. Exempt: <reason>' for a pure refactor")]
    if whole:
        out.append(f"{f} has examples and 'Examples: none'; keep one")
    ids = [e.id for e in found]
    out += [f"{i} is used twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for e in found:
        if bad := malformed(e):
            out.append(bad)
        if not place(e, s, repo):
            out.append(f"{e.id} tag [{e.tag}] names no repo or slice in pipeline.json; use [<repo>] or [<repo>/<slice>] "
                       "(pipeline.py set --slices adds slices)")
        if e.exempt and not ok & {e.id, "ALL"}:
            out.append(f"the exemption of {e.id} is not approved: it needs {how.replace('<IDs>', e.id)}")
    return out


def base_sha(repo, ref):
    """The commit the branch left ref at, so later commits on ref don't count as part of the change."""
    try:
        return T.git(repo, "merge-base", ref, "HEAD")
    except subprocess.CalledProcessError:
        return T.git(repo, "rev-parse", f"{ref}^{{commit}}")


def due(folder, s, repo):
    """[(example, base sha)] this repo must have proven now. A slice is due from the moment it is current,
    an example for the whole repo from the last slice on, against the ticket's own base."""
    slices = (s.get("slices") or {}).get(repo) or []
    done = (s.get("slice_done") or {}).get(repo) or {}
    current = next((x for x in slices if x not in done), None)
    out, start = [], base_sha(repo, s.get("base") or C.default_branch(repo))
    for e in parse(folder)[0]:
        at = place(e, s, repo)
        if not at or at[0] != repo:
            continue
        if at[1] is None:
            if current in (None, *slices[-1:]):
                out.append((e, start))
        elif at[1] in done or at[1] == current:
            i = slices.index(at[1])
            out.append((e, done[slices[i - 1]] if i else start))
    return out


def mapping(folder, name):
    """({example ID: test ID}, problems) from <repo>-example-tests.md."""
    f, out, bad = folder / f"{name}-example-tests.md", {}, []
    for i, test in re.findall(r"^\s*(?:[-*]\s+)?(E\d+)\s*:\s*(\S.*?)\s*$", f.read_text() if f.exists() else "", re.MULTILINE):
        if i in out:
            bad.append(f"{f.name} maps {i} twice; name one test per example")
        out[i] = test.strip("`")
    known = {e.id for e in parse(folder)[0]}
    return out, bad + [f"{f.name} maps {i}, which {source(folder).name} doesn't have" for i in out if i not in known]


# Proof keys and the ready gate

def split_test(test):
    """(file, [describe and test names])"""
    file, *names = re.split(r"::| > ", test, maxsplit=1)
    return file, re.split("::" if f"{file}::" in test else " > ", names[0]) if names else []


@functools.cache
def changes(repo, base, tree):
    """[(status, blob, path)] between the base and the current tree."""
    raw = T.git(repo, "diff", "--raw", "--no-renames", "--no-abbrev", "-z", base, tree).strip("\0").split("\0")
    return [(m.split()[4], m.split()[3], p) for m, p in zip(raw[::2], raw[1::2], strict=False)]


def proof_key(repo, tree, base, test, text, cmd):
    support = sorted((p, blob) for st, blob, p in changes(repo, base, tree) if SUPPORT.search(p) and st != "D")
    blob = T.git(repo, "ls-tree", tree, "--", split_test(test)[0])
    return hashlib.sha256(json.dumps([base, test, text, cmd, support, blob]).encode()).hexdigest()


def infer(conf):
    """({one_test command: the check it comes from}) for the check commands that start a known runner directly."""
    found = {}
    for check, cmd in conf.items():
        for pattern, line in RUNNERS if check != "test_root" else ():
            if m := pattern.match(" ".join(str(cmd).split())):
                found.setdefault(line.format(*m.groups()), check)
    return found


def config(name):
    """(command, opt-out reason, note): the note says where an inferred command comes from, or why there is none."""
    conf = C.load_toml(HERE / "checks.toml").get(name) or {}
    cmd, opt_out = conf.get("one_test"), conf.get("one_test_opt_out")
    if cmd or opt_out:
        return cmd, opt_out, ""
    found = infer(conf)
    if len(found) == 1:
        [(cmd, check)] = found.items()
        return cmd, None, f"one_test for {name} is worked out from its {check} check: {cmd}"
    return None, None, (f"its checks give more than one ({'; '.join(found)})" if found else
                        "none of its checks starts pytest, vitest or unittest directly")


def saved(folder, name):
    f = folder / "checks" / f"{name}-examples.json"
    return json.loads(f.read_text()) if f.exists() else {}


def problems(folder, repo, tree):
    """Why ticket.py ready refuses the round. Reads the saved results and runs no test."""
    repo, s = str(Path(T.git(repo, "rev-parse", "--show-toplevel")).resolve()), state(folder)
    if not enforced(folder, s):
        return []
    if out := plan_problems(folder, s, repo):
        return out
    if repo not in s.get("repos", [repo]):
        return [f"{repo} is not a checkout in pipeline.json, so its examples can't be matched"]
    name = T.repo_name(repo)
    tests, out = mapping(folder, name)
    cmd, opt_out, note = config(name)
    results, needs_cmd, refused = saved(folder, name), False, False
    for e, base in due(folder, s, repo):
        test = tests.get(e.id)
        if not test:
            if not e.exempt:
                out.append(f"{e.id} has no test: add '- {e.id}: <test ID>' to {name}-example-tests.md")
            continue
        if not cmd:
            needs_cmd = needs_cmd or not (opt_out or e.exempt)
            continue
        r = results.get(e.id) or {}
        if r.get("key") != proof_key(repo, tree, base, test, e.text, cmd):
            out.append(f"{e.id} has no result for the current base, tests and example text; run examples.py prove "
                       f"--ticket {folder.name} --repo {repo}")
        elif r["result"] in ADVICE:
            refused = refused or r["result"] != "PASSES_ON_BASE"  # that one ran fine, so the command is right
            out.append(f"{e.id} is {r['result']}: {ADVICE[r['result']]} ({test}: {r['message']})")
    if needs_cmd:
        out.append(f"no one_test command for {name}, so no example can be proven: {note}; " + ONE_TEST_HELP.format(name=name))
    if refused and note:
        out.append(f"{note}. If that is the wrong command, set one_test under [{name}] in ~/.ratified/bin/checks.local.toml")
    return out


def brief(folder, s, repo):
    """The reviewer's lines: each example beside its test, its result and its failure on the base."""
    if not enforced(folder, s):
        return []
    if whole := not parse(folder)[0] and parse(folder)[1]:
        return [f"Examples: none, by an approved exemption. Nothing was proven. Reason: {whole}. Judge whether the change fits that reason."]
    name = T.repo_name(repo)
    tests, results, (cmd, opt_out, _) = mapping(folder, name)[0], saved(folder, name), config(name)
    rows = []
    for e, _ in due(folder, s, repo):
        r = results.get(e.id) or {} if cmd else {}
        result = r.get("result") or ("EXEMPT" if e.exempt else "NOTHING PROVEN")
        if result in ("NEW_CODE", "FAILED_OTHER"):
            result += " (unproven)"
        rows.append(f"- {e.id}: {e.text} | Test: {tests.get(e.id, 'none')} | Result: {result}"
                    + (f" | Failure on the base: {r['message']}" if r.get("message") else ""))
    if not rows:
        return [f"Examples: none is due for {name} in this scope. Check that no requirement in this scope lacks one."]
    return [
        (f"Examples: {len(rows)} due, listed below. For each one, read the mapped test and confirm that it checks the same "
        "expected result as the example line. A changed expected result is Blocking."),
        *([f"Nothing was proven: {name} opts out of the example proof ({opt_out})."] if not cmd and opt_out else []),
        ("PROVEN means an assertion in the test fails without the change. It doesn't mean the example is right. NEW_CODE and "
        "FAILED_OTHER are not proof: judge from the test and the message whether the test would detect a wrong result."), *rows]


# Running one test

def link_modules(src, dest, root, export):
    """Link each package. A real folder keeps the runner's caches out of the checkout, and a workspace
    package points at the export's own copy instead of the checkout's current code."""
    dest.mkdir()
    for p in src.iterdir():
        if p.name.startswith((".vite", ".cache")):
            continue
        if p.name.startswith("@") and not p.is_symlink():
            link_modules(p, dest / p.name, root, export)
            continue
        real = p.resolve()
        own = real.is_relative_to(root) and "node_modules" not in real.relative_to(root).parts
        (dest / p.name).symlink_to(export / real.relative_to(root) if own else p)


def export(repo, ref, dest):
    C.export(repo, ref, dest)
    link = dest / "node_modules"  # shortcut: only the root node_modules, as in checks.py; nested installs are missing
    if link.is_symlink():
        src = link.resolve()
        link.unlink()
        link_modules(src, link, src.parent, dest)


# An editable install puts the checkout on sys.path: point those entries at the export, on both runs.
SHIM = """import os, sys
def move(p):
    for r in os.environ["RATIFIED_ROOTS"].split(os.pathsep):
        if isinstance(p, str) and (p == r or p.startswith(r + os.sep)) and not p.startswith(sys.prefix + os.sep):
            return os.environ["RATIFIED_EXPORT"] + p[len(r):]
    return p
sys.path[:] = [move(p) for p in sys.path]
for f in sys.meta_path:
    m = getattr(sys.modules.get(getattr(f, "__module__", "")), "MAPPING", None)
    if isinstance(m, dict):
        m.update({k: move(v) for k, v in m.items()})
"""


def run_test(cmd, repo, test, cwd):
    """One run: SimpleNamespace(state 'pass' | 'fail' | 'none', kind, type, message, frames)."""
    file, names = split_test(test)
    main = Path(T.git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent
    with tempfile.TemporaryDirectory(prefix="examples-run-") as d:
        report = Path(d) / "report.xml"
        (Path(d) / "sitecustomize.py").write_text(SHIM)
        values = {"test": test, "file": file, "report": report, "bin": HERE,
                  # vitest 5 joins describe and test names with " > ", older versions with a space
                  "name": "^" + "( > | )".join(map(re.escape, names)) + "$"}
        if "{python}" in cmd:
            values["python"] = C.venv_python(repo)
        try:
            argv = [part.format(**values) for part in shlex.split(cmd)]
        except (KeyError, IndexError, ValueError) as e:
            sys.exit(f"one_test has an unknown placeholder or bad quoting ({e}); known: python, test, file, name, report, bin")
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "npm_config_yes": "false", "RATIFIED_EXPORT": str(cwd),
               "RATIFIED_ROOTS": os.pathsep.join(dict.fromkeys([str(repo), str(main), str(main.resolve())])),
               "PYTHONPATH": os.pathsep.join(filter(None, [d, os.environ.get("PYTHONPATH")]))}
        try:
            p = subprocess.run(argv, check=False, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, errors="replace", timeout=TIMEOUT)
            output = p.stdout + p.stderr
        except (OSError, subprocess.TimeoutExpired) as e:
            output = str(e)
        try:
            return read_report(report.read_text(errors="replace"), cwd)
        except (OSError, ET.ParseError):
            return outcome("none", message="no JUnit report: " + C.summary(output).replace(f"{cwd}/", ""))


def outcome(state, kind="", etype="", message="", frames=()):
    return SimpleNamespace(state=state, kind=kind, type=etype, message=message, frames=list(frames))


def read_report(xml, cwd):
    cases, bad = {}, {}
    for c in ET.fromstring(xml).iter("testcase"):
        key = (c.get("classname"), c.get("name"))
        cases[key] = cases.get(key, False) or c.find("skipped") is None
        for x in c:
            if x.tag in ("failure", "error"):
                bad.setdefault(key, x)
    ran = [k for k, did in cases.items() if did]
    if len(ran) != 1:
        return outcome("none", message=f"{len(ran)} tests ran ({len(cases) - len(ran)} skipped)")
    if ran[0] not in bad:
        return outcome("pass")
    x, text = bad[ran[0]], (bad[ran[0]].text or "").replace(f"{cwd}/", "")
    message, etype = (x.get("message") or "").replace(f"{cwd}/", ""), x.get("type")
    # vitest reports a file that did not load under the file's name; with a failed hook it also lists the test, skipped
    load = message == "collection failure" or (ran[0][0] == ran[0][1] and len(cases) == 1)
    if not etype:  # pytest: the last "E   Type: message" line, or "file:line: Type" at the end
        errors = re.findall(r"^E\s+((?:\w+\.)*\w+)(?:: (.*))?$", text, re.MULTILINE)
        last = re.search(r":\d+: ((?:\w+\.)*\w+)\s*$", text)
        etype = last[1] if last and not load else errors[-1][0] if errors else ""
        if load and errors:
            message = ": ".join(filter(None, errors[-1]))
    return outcome("fail", "load" if load else "setup" if x.tag == "error" else "body", etype.rsplit(".", 1)[-1],
                   message or etype, frames(text, cwd))


def frames(text, cwd):
    """[(file, line)] in the exported code, outermost first."""
    out, js = [], False
    for line in text.splitlines():
        if m := re.match(r'(?:\s*File "(.+?)", line (\d+)|(?!E )([^\s>].*?):(\d+): )', line + " "):
            out.append((m[1] or m[3], int(m[2] or m[4])))
        elif m := re.match(r"\s*(?:❯|at) (.*?):(\d+):\d+\)?\s*$", line):
            js, words = True, m[1].replace("(", " ").split(" ")
            out += [(p, int(m[2])) for i in range(len(words)) if (p := " ".join(words[i:])) and (cwd / p).is_file()][:1]
    out = [(f, n) for f, n in out if not Path(f).is_absolute() and "node_modules" not in f and (cwd / f).is_file()]
    return out[::-1] if js else out


# Naming what the base lacks

MISSING_NAME = [re.compile(p) for p in (
    r"cannot import name '(\w+)'", r"(?<!'NoneType' object) has no attribute '(\w+)'", r"does not have the attribute '(\w+)'",
    r"name '(\w+)' is not defined", r"unexpected keyword argument '(\w+)'", r"(\w+)\(\) takes .*positional argument",
    r"([\w$]+)\)? is not (?:a function|a constructor|defined)\b", r"does not provide an export named '([\w$]+)'")]
PY_MODULE = re.compile(r"No module named '([\w.]+)'")
JS_MODULE = re.compile(r"(?:Cannot find (?:module|package)|Failed to resolve import|Failed to load url) ['\"]?([^\s'\"]+)")
JS_LOAD = re.compile(r"Cannot find (?:module|package) |Failed to resolve import |Failed to load url |Transform failed ")


def added_by_change(message, repo, base, tree):
    """The name or module in message that the base lacks and this change adds in product code, or None."""
    names = {m for p in MISSING_NAME for m in p.findall(message)}
    modules = {m.replace(".", "/") for m in PY_MODULE.findall(message)} | {
        re.sub(r"\.[cm]?[jt]sx?$", "", re.sub(r"^(\.{1,2}/|[@~]/)+", "", m)) for m in JS_MODULE.findall(message) if "/" in m}
    if not names and not modules:
        return None
    product = [(st, p) for st, _, p in changes(repo, base, tree) if st != "D" and not SUPPORT.search(p)]
    stems = [f"/{re.sub(r'(/(__init__|index))?[.][^./]+$', '', p)}/" for st, p in product if st == "A"]
    if found := next((m for m in modules if any(f"/{m}/" in s for s in stems)), None):
        return found
    if names and product:
        diff = T.git(repo, "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff", base, tree, "--", *[p for _, p in product])
        plus = "\n".join(line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++ "))
        return next((n for n in names if re.search(rf"(?<![\w$]){re.escape(n)}(?![\w$])", plus)
                     or any(s.endswith(f"/{n}/") for s in stems)), None)
    return None


def in_test(fails, test, cwd, repo):
    """True when the assertion failed in the test's own body, or in a test helper the body called.

    Raises T.CannotTell when the test file can't be parsed."""
    file, names = split_test(test)
    if not fails.frames or not SUPPORT.search(fails.frames[-1][0]):  # the assertion is in product code
        return False
    lines = [n for f, n in fails.frames if f == file]
    text = (cwd / file).read_text(errors="replace")
    if file.endswith(".py"):
        want = names[-1].split("[")[0] if names else ""
        return any(a <= n <= b for a, b in T.parse_python(repo, T.function_lines, text, want) for n in lines)
    # shortcut: an enclosing hook is found by indentation; unindented code reads as the test's own body
    src, hook = text.splitlines(), re.compile(r"\b(before|after)(Each|All)\s*\(")
    for n in lines:
        indent = 10**6
        for line in reversed(src[:n]):
            lead = len(line) - len(line.lstrip())
            if line.strip() and lead < indent:
                indent = lead
                if hook.search(line):
                    return False
    return bool(lines)


def classify(fails, test, cwd, repo, base, tree):
    """The result of a failure on the base."""
    if name := added_by_change(fails.message, repo, base, tree):
        return "NEW_CODE", f"{name} is new; {fails.message}"
    if fails.kind == "load" or fails.type in ("ImportError", "ModuleNotFoundError", "SyntaxError", "IndentationError") \
            or JS_LOAD.search(fails.message):
        return "LOAD_ERROR", fails.message
    # pytest.fail and pytest.raises report "Failed"; vitest reports a snapshot mismatch as a plain Error
    asserted = fails.type in ("AssertionError", "Failed") or fails.message.startswith("Snapshot `")
    try:
        if fails.kind == "body" and asserted and in_test(fails, test, cwd, repo):
            return "PROVEN", fails.message
    except T.CannotTell as e:
        return "FAILED_OTHER", f"cannot tell if the assertion is in the test: {e}; {fails.message}"
    return "FAILED_OTHER", fails.message


def prove(folder, repo):
    repo, s = str(Path(T.git(repo, "rev-parse", "--show-toplevel")).resolve()), state(folder)
    if not enforced(folder, s):
        print("no examples: this ticket started before examples existed, so nothing is checked")
        return 0
    name, tree = T.repo_name(repo), T.working_tree(repo)
    tests, out = mapping(folder, name)
    out = plan_problems(folder, s, repo) or out
    cmd, opt_out, note = config(name)
    if not out and cmd:
        if note:
            print(note)
        results = saved(folder, name)
        with tempfile.TemporaryDirectory(prefix="examples-") as d:
            d, ready = Path(d).resolve(), set()

            def copy(ref, base=None):
                dest = d / ref
                if ref not in ready:
                    export(repo, ref, dest)
                    for st, _, p in changes(repo, base, tree) if base else ():
                        if st != "D" and SUPPORT.search(p):
                            (dest / p).parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(copy(tree) / p, dest / p)
                    ready.add(ref)
                return dest

            for e, base in due(folder, s, repo):
                if not (test := tests.get(e.id)):
                    continue
                key = proof_key(repo, tree, base, test, e.text, cmd)
                old = results.get(e.id) or {}
                if old.get("key") == key and old["result"] not in ADVICE:
                    print(f"{e.id}: {old['result']} (unchanged) {test}")
                    continue
                file = split_test(test)[0]
                if not (copy(tree) / file).is_file():
                    result, message = "NOT_RUN", f"{file} is not in the working tree, or git ignores it"
                elif not SUPPORT.search(file):
                    result, message = "NOT_RUN", f"{file} is not a test path, so it can't be copied onto the base"
                elif (now := run_test(cmd, repo, test, copy(tree))).state != "pass":
                    result, message = ("FAILS_NOW" if now.state == "fail" else "NOT_RUN"), now.message
                elif e.exempt:
                    result, message = "EXEMPT", ""
                else:
                    was = run_test(cmd, repo, test, copy(base, base))
                    result, message = ("PASSES_ON_BASE", "") if was.state == "pass" else ("NOT_RUN", f"on the base: {was.message}") \
                        if was.state == "none" else classify(was, test, copy(base, base), repo, base, tree)
                message = " ".join(message.split())[:300]
                results[e.id] = {"key": key, "result": result, "test": test, "message": message, "base": base}
                print(f"{e.id}: {result} {test}" + (f"\n   {message}" if message else ""))
        (folder / "checks").mkdir(exist_ok=True)
        (folder / "checks" / f"{name}-examples.json").write_text(json.dumps(results, indent=1))
    elif not out and opt_out:
        print(f"nothing proven: {name} opts out ({opt_out})")
    out = problems(folder, repo, tree)
    for p in out:
        print(f"NOT PROVEN: {p}")
    return 1 if out else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["prove"])
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--repo", default=".")
    a = ap.parse_args()
    folder = Path("/tmp") / a.ticket
    if not folder.exists():
        sys.exit(f"no scratch folder {folder}")
    return prove(folder, a.repo)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Run one unittest test and write a JUnit report, for `one_test` in checks.toml.

  python3 run_unittest.py tests/test_x.py::Class::test_name REPORT

Run it without -I, so examples.py can point editable installs at its export.
The report has the shape pytest writes, because examples.py reads that one.
"""
import importlib
import sys
import traceback
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


def describe(exc):
    """(message, text): the frames as `file:line: ` and the error as an `E   ` line and at the end."""
    name = type(exc).__name__
    out = [f"{f.filename}:{f.lineno}: " for f in traceback.extract_tb(exc.__traceback__) if "/unittest/" not in f.filename]
    first = (str(exc).splitlines() or [""])[0]
    return f"{name}: {first}", "\n".join([*out[:-1], f"E   {name}: {first}", (out[-1] if out else "?:0: ") + name])


class Result(unittest.TestResult):
    bad = skip = None

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.bad = self.bad or ("failure", err[1])

    addError = addFailure

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err:
            self.bad = self.bad or ("failure", err[1])

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.skip = reason


def main():
    test, report = sys.argv[1:]
    file, *names = test.split("::")
    sys.path[0] = str(Path.cwd())  # not this script's folder: its module names could hide the repo's
    module = file.removesuffix(".py").replace("/", ".")
    suite = ET.Element("testsuite")
    case = ET.SubElement(suite, "testcase", classname=module, name=names[-1] if names else module)
    try:
        importlib.import_module(module)
        tests = unittest.defaultTestLoader.loadTestsFromName(".".join([module, *names]))
    except Exception as e:  # noqa: BLE001 - whatever stops the import is what the report must say
        ET.SubElement(case, "error", message="collection failure").text = describe(e)[1]
    else:
        result = Result()
        tests.run(result)
        if result.testsRun != 1:
            suite.remove(case)
        elif result.bad:
            message, text = describe(result.bad[1])
            ET.SubElement(case, result.bad[0], message=message).text = text
        elif result.skip is not None:
            ET.SubElement(case, "skipped")
    ET.ElementTree(suite).write(report)


if __name__ == "__main__":
    main()

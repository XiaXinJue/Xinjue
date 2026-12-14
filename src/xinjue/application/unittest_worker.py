"""Child process entry point for the fixed coding-workspace unittest profile."""
import json
from pathlib import Path
import re
import sys
import unittest


class TestResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.problems = []

    def addError(self, test, err):
        # Discovery wraps import exceptions in ImportError with the original traceback.
        missing = isinstance(err[1], ModuleNotFoundError) or (
            isinstance(err[1], ImportError) and re.search(r"^ModuleNotFoundError: No module named ",
                                                         str(err[1]), re.MULTILINE))
        self.problems.append((test.id(), "dependency_missing" if missing else "test_error"))
        super().addError(test, err)

    def addFailure(self, test, err):
        self.problems.append((test.id(), "assertion_failed"))
        super().addFailure(test, err)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.problems.append((subtest.id(), "assertion_failed" if issubclass(err[0], test.failureException)
                                  else "test_error"))
        super().addSubTest(test, subtest, err)


def main(result_path, selector):
    sys.path.insert(0, str(Path.cwd()))
    loader = unittest.TestLoader()
    # unittest matches fully qualified method names during discovery.
    if selector:
        loader.testNamePatterns = [selector, "*." + selector]
    suite = loader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2, resultclass=TestResult).run(suite)
    problems = result.problems + [(case.id(), "unexpected_success") for case in result.unexpectedSuccesses]
    kinds = {kind for _, kind in problems}
    if not result.wasSuccessful():
        status = next((kind for kind in ("test_error", "assertion_failed", "dependency_missing")
                       if kind in kinds), "test_failed")
    elif result.testsRun == 0:
        status = "no_tests"
    elif result.testsRun == len(result.skipped):
        status = "all_skipped"
    else:
        status = "passed"
    Path(result_path).write_text(json.dumps(dict(status=status, tests_run=result.testsRun,
        skipped=len(result.skipped), failed_tests=[{"id": key, "kind": kind} for key, kind in problems])),
        encoding="utf-8")
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

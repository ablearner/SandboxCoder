"""Contract and executable fixture checks for the fixed case catalog."""

import dataclasses
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from sandboxcoder.catalog import CASES, Case, get_case, list_cases


class CatalogTests(unittest.TestCase):
    def test_public_listing_and_lookup(self):
        self.assertEqual(len(CASES), 10)
        self.assertEqual(len(set(CASES)), 10)
        self.assertEqual(
            [field.name for field in dataclasses.fields(Case)],
            [
                "id",
                "title",
                "prompt",
                "source",
                "public_tests",
                "private_tests",
                "reference_source",
            ],
        )
        self.assertTrue(Case.__dataclass_params__.frozen)
        self.assertEqual(
            list_cases(),
            [
                {"id": case.id, "title": case.title, "prompt": case.prompt}
                for case in CASES.values()
            ],
        )
        for case_id, case in CASES.items():
            self.assertEqual(case_id, case.id)
            self.assertIs(get_case(case_id), case)
            self.assertTrue(case.prompt.strip())
            self.assertNotIn("reference_source", list_cases()[0])
        with self.assertRaises(KeyError):
            get_case("missing-case")

    def test_every_case_is_solvable_and_exposes_real_bug(self):
        for case in CASES.values():
            with self.subTest(case=case.id), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory)
                (workspace / "test_public.py").write_text(case.public_tests)
                (workspace / "test_private.py").write_text(case.private_tests)
                self.assertIn("unittest", case.public_tests)
                self.assertIn("unittest", case.private_tests)

                (workspace / "source.py").write_text(case.source)
                public = self.run_tests(workspace, "test_public.py")
                self.assertEqual(public.returncode, 0, public.stdout + public.stderr)
                private = self.run_tests(workspace, "test_private.py")
                self.assertNotEqual(private.returncode, 0, case.id)
                self.assertIn("AssertionError", private.stdout + private.stderr)
                self.assertNotIn("ERROR", private.stdout + private.stderr)

                (workspace / "source.py").write_text(case.reference_source)
                fixed = self.run_tests(workspace, "test_*.py")
                self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)

    @staticmethod
    def run_tests(workspace, pattern):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "unittest",
                "discover",
                "-s",
                str(workspace),
                "-p",
                pattern,
                "-v",
            ],
            cwd=workspace,
            check=False,
            text=True,
            capture_output=True,
            timeout=15,
        )


if __name__ == "__main__":
    unittest.main()

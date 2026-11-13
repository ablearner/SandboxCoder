"""A fixed catalog of small, self-contained Python repair tasks."""

from dataclasses import dataclass
from textwrap import dedent


@dataclass(frozen=True)
class Case:
    id: str
    title: str
    prompt: str
    source: str
    public_tests: str
    private_tests: str
    reference_source: str


def _case(id, title, prompt, source, public_tests, private_tests, reference_source):
    return Case(
        id,
        title,
        prompt,
        dedent(source).lstrip(),
        dedent(public_tests).lstrip(),
        dedent(private_tests).lstrip(),
        dedent(reference_source).lstrip(),
    )


_CASES = [
    _case(
        "slugify",
        "Collapse whitespace in a slug",
        "In source.py, fix slugify(text). Return lowercase words joined by one hyphen. "
        "Any run of whitespace (including tabs and newlines) separates words; leading and "
        "trailing whitespace is ignored. Empty or whitespace-only input returns an empty string.",
        """
        def slugify(text):
            return text.strip().lower().replace(" ", "-")
        """,
        """
        import unittest
        from source import slugify

        class PublicTests(unittest.TestCase):
            def test_simple_words(self):
                self.assertEqual(slugify("Hello World"), "hello-world")
        """,
        """
        import unittest
        from source import slugify

        class PrivateTests(unittest.TestCase):
            def test_runs_of_whitespace(self):
                self.assertEqual(slugify("  Red   Blue\tSky  "), "red-blue-sky")
        """,
        """
        def slugify(text):
            return "-".join(text.lower().split())
        """,
    ),
    _case(
        "merge_intervals",
        "Merge touching intervals",
        "In source.py, fix merge_intervals(intervals). Each input is a (start, end) pair "
        "with start <= end. Return sorted, merged pairs as tuples. Intervals that overlap "
        "or touch at an endpoint must merge. Do not mutate the input.",
        """
        def merge_intervals(intervals):
            merged = []
            for start, end in sorted(intervals):
                if merged and start < merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((start, end))
            return merged
        """,
        """
        import unittest
        from source import merge_intervals

        class PublicTests(unittest.TestCase):
            def test_overlap(self):
                self.assertEqual(merge_intervals([(3, 5), (1, 4)]), [(1, 5)])
        """,
        """
        import unittest
        from source import merge_intervals

        class PrivateTests(unittest.TestCase):
            def test_touching_endpoints(self):
                self.assertEqual(merge_intervals([(1, 3), (3, 6)]), [(1, 6)])
        """,
        """
        def merge_intervals(intervals):
            merged = []
            for start, end in sorted(intervals):
                if merged and start <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((start, end))
            return merged
        """,
    ),
    _case(
        "chunking",
        "Keep the final partial chunk",
        "In source.py, fix chunks(items, size). Return a list of consecutive list slices "
        "of at most size elements, preserving order. size is a positive integer. Include "
        "a final partial chunk; an empty input returns an empty list.",
        """
        def chunks(items, size):
            limit = len(items) - len(items) % size
            return [items[i:i + size] for i in range(0, limit, size)]
        """,
        """
        import unittest
        from source import chunks

        class PublicTests(unittest.TestCase):
            def test_exact_multiple(self):
                self.assertEqual(chunks([1, 2, 3, 4], 2), [[1, 2], [3, 4]])
        """,
        """
        import unittest
        from source import chunks

        class PrivateTests(unittest.TestCase):
            def test_partial_final_chunk(self):
                self.assertEqual(chunks([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]])
        """,
        """
        def chunks(items, size):
            return [items[i:i + size] for i in range(0, len(items), size)]
        """,
    ),
    _case(
        "csv_fields",
        "Respect quoted CSV fields",
        "In source.py, fix parse_row(row). Parse one standard CSV record and return a list "
        "of field strings. Commas inside double-quoted fields are data, and doubled quotes "
        "inside quoted fields represent one quote. The input contains exactly one record.",
        """
        def parse_row(row):
            return row.split(",")
        """,
        """
        import unittest
        from source import parse_row

        class PublicTests(unittest.TestCase):
            def test_plain_fields(self):
                self.assertEqual(parse_row("red,blue"), ["red", "blue"])
        """,
        """
        import unittest
        from source import parse_row

        class PrivateTests(unittest.TestCase):
            def test_quoted_comma(self):
                self.assertEqual(parse_row('red,"blue,green"'), ["red", "blue,green"])
        """,
        """
        import csv
        from io import StringIO

        def parse_row(row):
            return next(csv.reader(StringIO(row)))
        """,
    ),
    _case(
        "deduplicate",
        "Preserve first occurrence order",
        "In source.py, fix unique(items). Return a new list containing the first occurrence "
        "of each integer in items, in original order. The input list must not be changed.",
        """
        def unique(items):
            return sorted(set(items))
        """,
        """
        import unittest
        from source import unique

        class PublicTests(unittest.TestCase):
            def test_sorted_input(self):
                self.assertEqual(unique([1, 1, 2]), [1, 2])
        """,
        """
        import unittest
        from source import unique

        class PrivateTests(unittest.TestCase):
            def test_first_occurrence_order(self):
                self.assertEqual(unique([3, 1, 3, 2, 1]), [3, 1, 2])
        """,
        """
        def unique(items):
            return list(dict.fromkeys(items))
        """,
    ),
    _case(
        "binary_search",
        "Search the last candidate",
        "In source.py, fix binary_search(items, target). items is an ascending list of "
        "distinct integers. Return the zero-based index of target, or -1 if absent. "
        "An empty list returns -1.",
        """
        def binary_search(items, target):
            low, high = 0, len(items) - 1
            while low < high:
                mid = (low + high) // 2
                if items[mid] == target:
                    return mid
                if items[mid] < target:
                    low = mid + 1
                else:
                    high = mid - 1
            return -1
        """,
        """
        import unittest
        from source import binary_search

        class PublicTests(unittest.TestCase):
            def test_middle_element(self):
                self.assertEqual(binary_search([1, 3, 5], 3), 1)
        """,
        """
        import unittest
        from source import binary_search

        class PrivateTests(unittest.TestCase):
            def test_final_candidate(self):
                self.assertEqual(binary_search([1, 3, 5], 5), 2)
        """,
        """
        def binary_search(items, target):
            low, high = 0, len(items) - 1
            while low <= high:
                mid = (low + high) // 2
                if items[mid] == target:
                    return mid
                if items[mid] < target:
                    low = mid + 1
                else:
                    high = mid - 1
            return -1
        """,
    ),
    _case(
        "pagination",
        "Use one-based page numbers",
        "In source.py, fix page_slice(items, page, size). Return the elements on the "
        "requested page as a new list. Pages are numbered starting at 1; size is positive. "
        "An out-of-range page returns an empty list.",
        """
        def page_slice(items, page, size):
            start = page * size
            return list(items[start:start + size])
        """,
        """
        import unittest
        from source import page_slice

        class PublicTests(unittest.TestCase):
            def test_out_of_range(self):
                self.assertEqual(page_slice([1, 2], 3, 2), [])
        """,
        """
        import unittest
        from source import page_slice

        class PrivateTests(unittest.TestCase):
            def test_first_page(self):
                self.assertEqual(page_slice([1, 2, 3, 4], 1, 2), [1, 2])
        """,
        """
        def page_slice(items, page, size):
            start = (page - 1) * size
            return list(items[start:start + size])
        """,
    ),
    _case(
        "clamp",
        "Include the upper bound",
        "In source.py, fix clamp(value, lower, upper). All inputs are integers and "
        "lower <= upper. Return lower when value is below it, upper when value is above "
        "it, and value otherwise. Both bounds are inclusive.",
        """
        def clamp(value, lower, upper):
            return max(lower, min(value, upper - 1))
        """,
        """
        import unittest
        from source import clamp

        class PublicTests(unittest.TestCase):
            def test_inside_bounds(self):
                self.assertEqual(clamp(3, 1, 5), 3)
        """,
        """
        import unittest
        from source import clamp

        class PrivateTests(unittest.TestCase):
            def test_upper_bound(self):
                self.assertEqual(clamp(5, 1, 5), 5)
        """,
        """
        def clamp(value, lower, upper):
            return max(lower, min(value, upper))
        """,
    ),
    _case(
        "flatten",
        "Flatten nested lists recursively",
        "In source.py, fix flatten(items). items is a list containing integers or nested "
        "lists of the same kind. Return a new flat list of integers in left-to-right order. "
        "Empty nested lists contribute no elements.",
        """
        def flatten(items):
            result = []
            for item in items:
                if isinstance(item, list):
                    result.extend(item)
                else:
                    result.append(item)
            return result
        """,
        """
        import unittest
        from source import flatten

        class PublicTests(unittest.TestCase):
            def test_one_level(self):
                self.assertEqual(flatten([1, [2, 3]]), [1, 2, 3])
        """,
        """
        import unittest
        from source import flatten

        class PrivateTests(unittest.TestCase):
            def test_deeper_nesting(self):
                self.assertEqual(flatten([1, [2, [3]], [], 4]), [1, 2, 3, 4])
        """,
        """
        def flatten(items):
            result = []
            for item in items:
                if isinstance(item, list):
                    result.extend(flatten(item))
                else:
                    result.append(item)
            return result
        """,
    ),
    _case(
        "retry",
        "Allow the final attempt",
        "In source.py, fix retry(action, attempts). Call the zero-argument action up to "
        "attempts times (a positive integer). Return its first successful result. Retry "
        "only ValueError; if all attempts raise ValueError, raise the last ValueError.",
        """
        def retry(action, attempts):
            for _ in range(attempts - 1):
                try:
                    return action()
                except ValueError:
                    pass
            return None
        """,
        """
        import unittest
        from source import retry

        class PublicTests(unittest.TestCase):
            def test_immediate_success(self):
                self.assertEqual(retry(lambda: 7, 2), 7)
        """,
        """
        import unittest
        from source import retry

        class PrivateTests(unittest.TestCase):
            def test_success_on_final_attempt(self):
                calls = []
                def action():
                    calls.append(1)
                    if len(calls) == 1:
                        raise ValueError("try again")
                    return 9
                self.assertEqual(retry(action, 2), 9)
        """,
        """
        def retry(action, attempts):
            for index in range(attempts):
                try:
                    return action()
                except ValueError:
                    if index == attempts - 1:
                        raise
        """,
    ),
]


CASES = {case.id: case for case in _CASES}


def get_case(case_id):
    return CASES[case_id]


def list_cases():
    return [{"id": case.id, "title": case.title, "prompt": case.prompt} for case in CASES.values()]

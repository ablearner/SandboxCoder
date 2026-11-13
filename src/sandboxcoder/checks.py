"""Trusted behavioral oracles. Expected values stay in the controller, never the sandbox.

Each snippet sets ``value`` or raises an expected exception. Only these fixed snippets,
not client-provided programs, are used by the verifier. Candidate code always runs in Docker.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    name: str
    code: str
    expected: dict


def value(name, code, expected):
    return Check(name, code, {"value": expected})


def error(name, code, kind, message):
    return Check(name, code, {"error": kind, "message": message})


CHECKS = {
    "slugify": [
        value("whitespace", "value = source.slugify('  Red   Blue\\tSky\\n  ')", "red-blue-sky"),
        value("empty", "value = source.slugify('')", ""),
        value("blank", "value = source.slugify(' \\t\\n ')", ""),
        value("single-word", "value = source.slugify('HeLLo')", "hello"),
    ],
    "merge_intervals": [
        value("touching", "value = source.merge_intervals([(3, 6), (1, 3)])", [[1, 6]]),
        value(
            "nested-disjoint",
            "value = source.merge_intervals([(1, 9), (2, 3), (12, 15)])",
            [[1, 9], [12, 15]],
        ),
        value("empty", "value = source.merge_intervals([])", []),
        value(
            "immutable",
            "items = [(3, 5), (1, 4)]\nresult = source.merge_intervals(items)\nvalue = [result, items]",
            [[[1, 5]], [[3, 5], [1, 4]]],
        ),
    ],
    "chunking": [
        value("partial", "value = source.chunks([1, 2, 3, 4, 5], 2)", [[1, 2], [3, 4], [5]]),
        value("large-size", "value = source.chunks([1, 2], 5)", [[1, 2]]),
        value("empty", "value = source.chunks([], 2)", []),
        value("size-one", "value = source.chunks([1, 2], 1)", [[1], [2]]),
    ],
    "csv_fields": [
        value(
            "quoted-comma",
            """value = source.parse_row('red,"blue,green"')""",
            ["red", "blue,green"],
        ),
        value("escaped-quotes", """value = source.parse_row('"a""b",c')""", ['a"b', "c"]),
        value("empty-fields", """value = source.parse_row(',"",x,')""", ["", "", "x", ""]),
        value("plain", "value = source.parse_row('a,b')", ["a", "b"]),
    ],
    "deduplicate": [
        value("order", "value = source.unique([3, 1, 3, 2, 1])", [3, 1, 2]),
        value("empty", "value = source.unique([])", []),
        value("negative", "value = source.unique([-1, 0, -1, 2, 0])", [-1, 0, 2]),
        value(
            "immutable",
            "items = [3, 1, 3]\nresult = source.unique(items)\nvalue = [result, items]",
            [[3, 1], [3, 1, 3]],
        ),
    ],
    "binary_search": [
        value("last", "value = source.binary_search([1, 3, 5], 5)", 2),
        value("first", "value = source.binary_search([1, 3, 5], 1)", 0),
        value("singleton", "value = source.binary_search([9], 9)", 0),
        value("missing", "value = source.binary_search([1, 3, 5], 4)", -1),
        value("empty", "value = source.binary_search([], 3)", -1),
    ],
    "pagination": [
        value("first", "value = source.page_slice([1, 2, 3, 4], 1, 2)", [1, 2]),
        value("second", "value = source.page_slice([1, 2, 3, 4], 2, 2)", [3, 4]),
        value("partial", "value = source.page_slice([1, 2, 3], 2, 2)", [3]),
        value("out-of-range", "value = source.page_slice([1, 2], 3, 2)", []),
        value("empty", "value = source.page_slice([], 1, 2)", []),
    ],
    "clamp": [
        value("upper-inclusive", "value = source.clamp(5, 1, 5)", 5),
        value("above", "value = source.clamp(9, 1, 5)", 5),
        value("below", "value = source.clamp(-1, 1, 5)", 1),
        value("inside", "value = source.clamp(3, 1, 5)", 3),
        value("equal-bounds", "value = source.clamp(7, 2, 2)", 2),
    ],
    "flatten": [
        value("nested", "value = source.flatten([1, [2, [3]], [], 4])", [1, 2, 3, 4]),
        value("empty", "value = source.flatten([[], [[]], []])", []),
        value("flat", "value = source.flatten([1, 2, 3])", [1, 2, 3]),
        value(
            "immutable",
            "items = [1, [2, [3]]]\nresult = source.flatten(items)\nvalue = [result, items]",
            [[1, 2, 3], [1, [2, [3]]]],
        ),
    ],
    "retry": [
        value("immediate", "value = source.retry(lambda: 7, 1)", 7),
        value(
            "final-attempt",
            """calls = []
def action():
    calls.append(1)
    if len(calls) < 3:
        raise ValueError('retry')
    return 9
value = [source.retry(action, 3), len(calls)]""",
            [9, 3],
        ),
        error(
            "last-exception",
            """calls = []
def action():
    calls.append(1)
    raise ValueError(str(len(calls)))
value = source.retry(action, 3)""",
            "ValueError",
            "3",
        ),
        error(
            "one-failure",
            "def action():\n    raise ValueError('last')\nvalue = source.retry(action, 1)",
            "ValueError",
            "last",
        ),
        error(
            "other-exception",
            "def action():\n    raise TypeError('stop')\nvalue = source.retry(action, 3)",
            "TypeError",
            "stop",
        ),
    ],
}

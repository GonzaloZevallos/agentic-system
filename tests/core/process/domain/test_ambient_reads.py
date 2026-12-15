"""Ambient reads: only a genuinely new clock or environment read in `domain/` or `application/`
yields an entry; a docstring, a comment, a bare import, a moved read and an adapter never do."""

import pytest

from agentic.core.process.domain import ambient_reads as ar
from agentic.core.process.domain.design_size import REVIEWED_MARK, Texts

DOMAIN = "agentic/core/process/domain/sample_mod.py"
OTHER = "agentic/core/process/application/sample_app.py"
BASE = "import os\n\nVALUE = 1\n"


def symbols(*files: Texts) -> list[tuple[str, int, str]]:
    return [(read.path, read.line, read.symbol) for read in ar.new_reads(files)]


def test_a_docstring_and_a_comment_naming_os_environ_yield_nothing():
    head = '"""Reads os.environ["X"] and os.getenv("Y")."""\n# os.environ["Z"]\nVALUE = 1\n'
    assert symbols(Texts(DOMAIN, "VALUE = 1\n", head, None)) == []


def test_a_bare_import_yields_nothing():
    head = "import os\nimport time\nfrom datetime import datetime\nfrom os import environ\n"
    assert symbols(Texts(DOMAIN, "", head, None)) == []


def test_a_constant_moved_within_a_file_yields_nothing():
    base = 'import os\n\nA = os.environ["X"]\n\n\ndef f():\n    return 1\n'
    head = 'import os\n\n\ndef f():\n    return 1\n\n\nA = os.environ["X"]\n'
    assert symbols(Texts(DOMAIN, base, head, None)) == []


def test_a_read_moved_between_two_touched_files_yields_nothing():
    read = "import time\n\nSTART = time.time()\n"
    files = [Texts(DOMAIN, read, "VALUE = 1\n", None), Texts(OTHER, "VALUE = 1\n", read, None)]
    assert symbols(*files) == []


def test_an_adapters_path_never_counts():
    path = "agentic/core/process/adapters/git/sample_port.py"
    assert symbols(Texts(path, BASE, BASE + "X = os.getenv('A')\n", None)) == []
    assert not ar.counts("agentic/core/process/domain/composition.py")
    assert not ar.counts("tests/core/process/domain/test_sample.py")
    assert not ar.counts("agentic/shared/sample.py")
    assert ar.counts(DOMAIN) and ar.counts(OTHER)


@pytest.mark.parametrize(
    ("head", "symbol"),
    [
        ("import os as o\n\nX = o.getenv('A')\n", "os.getenv"),
        ("from os import getenv\n\nX = getenv('A')\n", "os.getenv"),
        ("import time as t\n\nX = t.monotonic()\n", "time.monotonic"),
        ("from time import time\n\nX = time()\n", "time.time"),
        ("from datetime import datetime as dt\n\nX = dt.now()\n", "datetime.now"),
        ("import datetime\n\nX = datetime.datetime.utcnow()\n", "datetime.utcnow"),
        ("from datetime import date\n\nX = date.today()\n", "date.today"),
        ("import datetime\n\nX = datetime.date.today()\n", "date.today"),
        ("import os\n\nX = os.environ['A']\n", "os.environ"),
        ("import os\n\nX = os.environ.get('A')\n", "os.environ"),
        ("from os import environ as e\n\nX = e['A']\n", "os.environ"),
    ],
)
def test_an_aliased_import_is_resolved_and_a_new_read_yields_one_entry(head, symbol):
    assert symbols(Texts(DOMAIN, "", head, None)) == [(DOMAIN, 3, symbol)]


def test_a_name_that_is_not_an_import_is_not_a_clock():
    head = "def f(time):\n    return time.time()\n"
    assert symbols(Texts(DOMAIN, "", head, None)) == []


def test_a_genuinely_new_read_is_listed_with_file_line_and_symbol_only_where_it_grew():
    head = BASE + "\n\ndef f():\n    return os.getenv('A')\n"
    grown = Texts(DOMAIN, BASE, head, None)
    untouched = Texts(OTHER, BASE + "Y = os.getenv('B')\n", BASE + "Y = os.getenv('B')\n", None)
    assert symbols(grown, untouched) == [(DOMAIN, 7, "os.getenv")]


def test_a_second_read_of_a_symbol_the_base_already_had_lists_every_head_occurrence_in_that_file():
    base = "import time\n\nA = time.time()\n"
    head = base + "B = time.time()\n"
    assert symbols(Texts(DOMAIN, base, head, None)) == [
        (DOMAIN, 3, "time.time"),
        (DOMAIN, 4, "time.time"),
    ]


def test_an_entry_is_marked_when_the_reviewed_text_has_the_same_count():
    head = BASE + "X = os.getenv('A')\n"
    [read] = ar.new_reads([Texts(DOMAIN, BASE, head, head)])
    assert read.reviewed
    [unmarked] = ar.new_reads([Texts(DOMAIN, BASE, head, BASE)])
    assert not unmarked.reviewed
    [more] = ar.new_reads([Texts(DOMAIN, BASE, head + "Y = os.getenv('B')\n", head)])[:1]
    assert not more.reviewed


def test_unparseable_source_is_unmeasured_and_contributes_nothing():
    files = [Texts(DOMAIN, BASE, "def f(:\n", None)]
    assert ar.new_reads(files) == ()
    assert ar.unparseable(files) == (DOMAIN,)
    assert f"`{DOMAIN}`" in ar.section(files)


def test_the_section_lists_new_reads_with_marks_and_is_one_fixed_line_otherwise():
    head = BASE + "X = os.getenv('A')\n"
    text = ar.section([Texts(DOMAIN, BASE, head, head)])
    assert text.startswith(f"### {ar.HEADING}\n")
    assert f"- `{DOMAIN}:4` reads `os.getenv` ({REVIEWED_MARK})" in text
    clean = ar.section([Texts(DOMAIN, BASE, BASE, None)])
    assert clean.count("\n") == 2 and "adds no read" in clean

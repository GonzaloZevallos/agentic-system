import pytest

from tests.remediation import remediation


def test_a_remediation_is_one_line_with_the_rule_and_the_fix():
    line = remediation("agentic/x.py imports the adapter", "import the port instead")
    assert "\n" not in line
    assert "agentic/x.py imports the adapter" in line
    assert "import the port instead" in line
    assert line.index("agentic/x.py") < line.index("import the port instead")


def test_a_fix_that_spans_lines_is_refused():
    with pytest.raises(ValueError, match="one line"):
        remediation("rule", "first\nsecond")

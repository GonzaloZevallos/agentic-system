"""The one formatter of the failure lines this repo's architecture guards add (GH-1439)."""


def remediation(rule: str, fix: str) -> str:
    """One line: what was violated, then the fix written for an agent that reads it cold."""
    if "\n" in fix or "\n" in rule:
        raise ValueError("a remediation is one line: the fix cannot hold a newline")
    return f"{rule}. Fix: {fix}"

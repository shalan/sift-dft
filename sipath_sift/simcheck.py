"""Simulator diagnostics take precedence over exit status and testbench markers."""
import re
from pathlib import Path

from sipath.tools.run import run_tool


_DIAGNOSTIC = re.compile(
    r"^\s*(?:#\s*)?(?:\*\*\s*)?%?(?:error|fatal)(?:\b|_)"
    r"|:\s*(?:error|fatal)\b"
    r"|\bassert(?:ion)?\b.*\b(?:fail(?:s|ed|ure)?|violated)\b"
    r"|\bfailed\s+assertion\b", re.I)


def first_diagnostic(log):
    return next((line.strip() for line in log.splitlines() if _DIAGNOSTIC.search(line)), None)


class SimulationError(RuntimeError):
    """The first failing diagnostic, including its source location when available."""


def run_checked(ctx, args, log, **kwargs):
    try:
        output = run_tool(ctx, args, log, **kwargs)
    except RuntimeError as exc:
        # ToolFailed includes only a tail. Inspect the entire log for earlier errors.
        text = Path(log).read_text(errors="replace") if Path(log).is_file() else str(exc)
        diagnostic = first_diagnostic(text)
        if diagnostic:
            raise SimulationError(diagnostic) from exc
        raise
    diagnostic = first_diagnostic(output)
    if diagnostic:
        raise SimulationError(diagnostic)
    return output

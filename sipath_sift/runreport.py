"""SiFT's section in sipath's run report (``report.md``, after the Steps table): the DFT verdict of the result's
sift_replay attempt, as SiFT's own report gives it, with a link to that report; without a replay, the ATPG
figures. A module of its own, imported by the package only: no step depends on it."""
from __future__ import annotations

import os

from sipath import registry

from .faults import display_pct


def section(run: dict) -> str | None:
    """The DFT section's Markdown for ``run`` (sipath's report data: ``chain``, ``workdir``), or None (no SiFT
    attempt in the result's chain)."""
    chain = run.get("chain") or []
    rep = [a for a in chain if a.get("step") == "sift_replay"]
    if rep:
        a = rep[-1]
        out = a.get("outputs") or {}
        md = (out.get("reports") or {}).get("sift")
        lines = []
        if md and os.path.isfile(md):
            with open(md, errors="replace") as fh:
                text = fh.read().splitlines()
            start = next((k for k, ln in enumerate(text) if ln.startswith("## DFT verification")), None)
            if start is not None:
                end = next((k for k in range(start + 1, len(text)) if text[k].startswith("## ")), len(text))
                verdict = text[start].split(":", 1)[-1].strip()
                lines = [f"SiFT's verdict: **{verdict}** ({a['id']})."] + text[start + 1:end]
                while lines and not lines[-1].strip():
                    lines.pop()
            rel = os.path.relpath(md, run.get("workdir") or os.path.dirname(md))
            lines += ["", f"SiFT's report: [{rel}]({rel})."]
        elif out.get("sift_verdict"):
            lines = [f"{out['sift_verdict']} ({a['id']}); SiFT's report is missing."]
        return "\n".join(lines) or None
    atpg = [a for a in chain if a.get("step") == "sift_atpg"]
    if atpg:
        m = atpg[-1].get("metrics") or {}
        cov = m.get("sift_test_coverage", m.get("sift_coverage"))
        if cov is None:
            return None
        return (f"{m.get('sift_patterns', '?')} stuck-at patterns, test coverage {display_pct(cov)} % "
                f"({atpg[-1]['id']}); not replayed (no sift_replay in the flow).")
    return None


def chip_section(run):
    """Keep chip comparisons separate from wrapper ATPG and replay."""
    rows = []
    for attempt in run.get("chain", []):
        checks = (attempt.get("outputs") or {}).get("checks") or {}
        for name, check in checks.items():
            if name.startswith("sift_chip_"):
                rows.append(f"- `{name}` **{check['status']}** — {check.get('detail', '')}")
    return "\n".join(rows) or None


if hasattr(registry, "report_section"):  # sipath #219; older sipath has no plugin report sections
    registry.report_section("DFT")(section)
    registry.report_section("Assembled-chip DFT")(chip_section)

"""Print ledger KPIs: closing line value (CLV) and paper results.

Usage:
    python -m app.report            # print the report
    python -m app.report --grade    # fetch final scores first (2 API credits if needed)
"""

from __future__ import annotations

import sys

from app.adapters.odds_api import sport_label
from app.core import store


def _pct(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x * 100:+.{digits}f}%"


def build_report() -> str:
    header = f"{'Market':<22}{'Signals':>8}{'Closed':>8}{'AvgEdge':>9}{'AvgCLV':>9}{'Beat%':>7}{'W-L-P':>10}{'PnL':>10}{'ROI':>8}"
    lines = [header, "-" * len(header)]
    for r in store.summary():
        beat = "-" if r["beat_close"] is None else f"{r['beat_close'] * 100:.0f}%"
        roi = _pct(r["pnl"] / r["staked"], 1) if r["staked"] else "-"
        record = f"{r['wins']}-{r['losses']}-{r['pushes']}"
        name = f"{sport_label(r['sport'])} {r['market']}" if r.get("sport") else r["market"]
        lines.append(
            f"{name[:21]:<22}{r['signals']:>8}{r['with_close']:>8}{_pct(r['avg_edge']):>9}"
            f"{_pct(r['avg_clv']):>9}{beat:>7}{record:>10}{r['pnl']:>+10.2f}{roi:>8}"
        )
    lines += [
        "",
        "Signals: first alert per pick. Closed: signals with a later Pinnacle snapshot before kickoff.",
        "AvgCLV: EV of the alerted price against the closing fair probability. Positive is good.",
        "PnL/ROI: paper results at the recommended stake. Player props are not graded.",
    ]
    return "\n".join(lines)


def main(argv: list[str]) -> None:
    if "--grade" in argv:
        from app.main import grade_results

        grade_results()
    print(build_report())


if __name__ == "__main__":
    main(sys.argv[1:])

"""Build the candidate partner migration without executing it."""
from pathlib import Path
import re

FILES = ["partner_credit_candidate.sql","partner_verified_purchase.sql","partner_reward_summary.sql","partner_settlement_prepare.sql","partner_token_purchase_events.sql"]


def build(root: Path) -> str:
    parts = ["BEGIN;"]
    for name in FILES:
        sql = (root / name).read_text(encoding="utf-8")
        boundaries = list(re.finditer(r"(?im)^[ \\t]*(BEGIN|COMMIT|ROLLBACK)[ \\t]*;[ \\t]*$", sql))
        if [m.group(1).upper() for m in boundaries] != ["BEGIN", "COMMIT"]:
            raise ValueError(f"Unexpected transaction boundaries: {name}")
        first, last = boundaries
        parts.append(f"-- Source: {name}\\n" + sql[:first.start()] + sql[first.end():last.start()] + sql[last.end():])
    parts.append("COMMIT;")
    return "\\n".join(parts) + "\\n"


if __name__ == "__main__":
    print(build(Path(__file__).resolve().parent), end="")

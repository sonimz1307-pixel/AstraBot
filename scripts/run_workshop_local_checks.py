"""Run the Workshop API and Edge checks with test data and no external services."""

import os
from pathlib import Path
import subprocess
import sys


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    tests = root / "tests"
    browser_env = os.environ.copy()
    browser_env.setdefault("NABEX_TEST_BROWSER_CHANNEL", "msedge")

    print("Workshop API checks", flush=True)
    subprocess.run(
        [sys.executable, str(tests / "workshop_release_gates.py")],
        cwd=root,
        check=True,
    )

    for test in (
        "test_workshop_favorites_retry.mjs",
        "test_workshop_like_session.mjs",
        "test_workshop_ya_lechu_mobile.mjs",
    ):
        print(f"Workshop Edge checks: {test}", flush=True)
        subprocess.run(
            ["node", str(tests / test)],
            cwd=root,
            env=browser_env,
            check=True,
        )


if __name__ == "__main__":
    main()

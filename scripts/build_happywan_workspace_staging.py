"""Create both Workspace staging builds without changing the checked-in site."""
import argparse
import re
import shutil
import tempfile
from pathlib import Path

from happywan_config import WORKSPACE_STAGING_API_ORIGINS

ROOT = Path(__file__).resolve().parents[1]
BUILDS = {"timeweb": "production/timeweb/site", "workspace": "web_workspace_frontend"}
API_DECLARATION = re.compile(
    rb"^const FIXED_API_BASE = [^;]+;(?=\r?\nconst DEFAULT_API_BASE = FIXED_API_BASE;)",
    re.MULTILINE,
)


def build(output: Path, api_origin: str) -> None:
    if api_origin not in WORKSPACE_STAGING_API_ORIGINS:
        raise ValueError("Workspace staging builds require an approved staging API origin")
    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="workspace-staging-") as scratch:
        staged = Path(scratch) / "builds"
        staged.mkdir()
        for name, source in BUILDS.items():
            destination = staged / name
            shutil.copytree(ROOT / source, destination)
            app = destination / "app.js"
            source_bytes, count = API_DECLARATION.subn(
                f"const FIXED_API_BASE = '{api_origin}';".encode("ascii"), app.read_bytes()
            )
            if count != 1:
                raise ValueError(f"{source}/app.js must declare exactly one Workspace API base")
            app.write_bytes(source_bytes)
        staged.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--api-origin", required=True, choices=sorted(WORKSPACE_STAGING_API_ORIGINS))
    args = parser.parse_args()
    build(args.output.resolve(), args.api_origin)

"""Run all labelled policy and PostgreSQL scenarios on a disposable database."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="memorymesh-evaluation-") as directory:
        generated_report = Path(directory) / "report.json"
        env = os.environ.copy()
        env["MEMORYMESH_EVALUATION_REPORT_PATH"] = str(generated_report)
        subprocess.run(
            [
                sys.executable,
                "scripts/run_isolated_postgres_tests.py",
                "tests/test_evaluation_postgres.py",
                "-q",
            ],
            cwd=BACKEND,
            env=env,
            check=True,
        )
        report = json.loads(generated_report.read_text())

    encoded = json.dumps(report, sort_keys=True, indent=2) + "\n"
    if args.output is None:
        sys.stdout.write(encoded)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded)
        print(f"Wrote {report['scenario_count']} labelled results to {args.output}")


if __name__ == "__main__":
    main()

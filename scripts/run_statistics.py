"""Run statistics on a published Matrix curation.

The settings file names the preprocessing and the methods to run, for example
{"normalization": {"method": "QCMedianPQN"}, "transformation": "LogNorm",
"analyses": {"pca": {}, "volcano": {"comparisons": [{"group1": "A", "group2": "B"}]}}}.
Each comparison gets its own volcano folder and Benjamini-Hochberg family.
Results go to a new statistics_<time> folder inside the curation.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from xic_extractor.statistics.inputs import read_curated_matrix
from xic_extractor.statistics.publication import default_output_dir, write_statistics
from xic_extractor.statistics.run import StatisticsConfig, analyze_curated_matrix


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "curation_dir", type=Path, help="matrix_curation_<time> folder to analyze"
    )
    parser.add_argument(
        "--config", type=Path, required=True, help="JSON statistics settings"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="New folder for the results (default: statistics_<time> inside "
        "the curation folder)",
    )
    args = parser.parse_args(argv)
    try:
        config = StatisticsConfig.from_dict(
            json.loads(args.config.read_text(encoding="utf-8"))
        )
        result = analyze_curated_matrix(read_curated_matrix(args.curation_dir), config)
        summary = write_statistics(
            result, args.output_dir or default_output_dir(args.curation_dir)
        )
    except (OSError, ValueError, TypeError) as error:
        print(f"xic-statistics: {error}", file=sys.stderr)
        return 1
    print(summary.parent)
    for name, method in result.methods.items():
        print(
            f"{name}: {method.status}{f' ({method.reason})' if method.reason else ''}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

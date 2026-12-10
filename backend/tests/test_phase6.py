"""Phase 6 tests: evaluation harness metrics and CSV export."""

import csv
from pathlib import Path

from backend.evaluate import format_table, run_benchmark, write_csv


def test_evaluation_harness_runs_and_writes_csv(tmp_path: Path):
    rows = run_benchmark(n_requests=40, seed=42)
    assert len(rows) == 8  # 4 traffic modes x 2 algorithms

    for row in rows:
        assert row["requests"] == 40
        assert row["completed"] == 40
        assert row["avg_wait_s"] >= 0.0
        assert row["p95_wait_s"] >= row["avg_wait_s"]
        assert row["max_wait_s"] >= row["p95_wait_s"]
        assert row["failed_boardings"] >= 0
        assert row["eta_mae_s"] >= 0.0

    table = format_table(rows)
    assert "nearest_car" in table
    assert "liftsense" in table

    csv_file = tmp_path / "results.csv"
    write_csv(rows, str(csv_file))
    assert csv_file.exists()
    with open(csv_file, encoding="utf-8") as fh:
        parsed = list(csv.DictReader(fh))
    assert len(parsed) == 8

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SRC_DIRECTORY = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src")
)
sys.path.insert(0, SRC_DIRECTORY)

from benchmark_index import benchmark_size as benchmark_index_size
from benchmark_partitioning import benchmark_size as benchmark_partitioning_size


class BenchmarksTest(unittest.TestCase):

    def test_index_benchmark_reports_both_insert_modes(self):
        documents = [
            {"id": f"test:{value}", "group": value}
            for value in range(5)
        ]
        args = SimpleNamespace(
            seed=42,
            index_repetitions=1,
            repetitions=1,
            warmup=0,
            insert_repetitions=2,
        )

        with tempfile.TemporaryDirectory() as directory:
            with contextlib.redirect_stdout(io.StringIO()):
                rows = benchmark_index_size(
                    len(documents),
                    documents,
                    ["id", "group"],
                    args,
                    Path(directory),
                    {},
                )

        insert_modes = {
            row["mode"] for row in rows if row["scenario"] == "insert"
        }
        self.assertEqual(insert_modes, {"plain", "indexed"})

    def test_partitioning_benchmark_reports_read_and_insert_modes(self):
        documents = [
            {"id": f"test:{value}", "group": value}
            for value in range(10)
        ]
        args = SimpleNamespace(
            partition_count=2,
            partition_repetitions=1,
            repetitions=1,
            warmup=0,
            insert_repetitions=2,
            seed=42,
        )

        with tempfile.TemporaryDirectory() as directory:
            with contextlib.redirect_stdout(io.StringIO()):
                rows = benchmark_partitioning_size(
                    len(documents),
                    documents,
                    args,
                    Path(directory),
                    {},
                )

        read_modes = {
            row["mode"] for row in rows if row["scenario"] == "read"
        }
        insert_modes = {
            row["mode"] for row in rows if row["scenario"] == "insert"
        }
        self.assertEqual(read_modes, {"plain", "partitioned"})
        self.assertEqual(insert_modes, {"plain", "partitioned"})
        read_rows = [row for row in rows if row["scenario"] == "read"]
        self.assertTrue(all(row["lines_read"] <= 1 for row in read_rows))
        insert_rows = [row for row in rows if row["scenario"] == "insert"]
        self.assertTrue(all(row["lines_read"] == 0 for row in insert_rows))
        self.assertTrue(all(row["index_field"] == "id" for row in rows))
        build_row = next(
            row for row in rows if row["scenario"] == "partition_build"
        )
        self.assertGreater(build_row["partition_bytes"], 0)

import argparse
import csv
import glob
import os
import platform
import random
import shutil
import sys
from pathlib import Path

from benchmark_index import (
    Database,
    Stats,
    bench_pair,
    counted,
    load_documents,
    pick_keys,
    summarize,
    time_once,
    write_dataset,
)


def remove_database_files(path):
    for leftover in glob.glob(f"{path}*"):
        if os.path.isfile(leftover):
            os.remove(leftover)


def copy_database(source_path, copy_dir):
    shutil.rmtree(copy_dir, ignore_errors=True)
    copy_dir.mkdir(parents=True)
    for path in glob.glob(f"{source_path}*"):
        shutil.copy(path, copy_dir)
    return Database(str(copy_dir / Path(source_path).name))


def benchmark_size(size, documents, args, workdir, base_row):
    base_row = {**base_row, "index_field": "id"}
    rows = []
    rng = random.Random(args.seed + size)
    plain_path = workdir / f"partition_plain_{size}.jsonl"
    plain_db_path = str(plain_path)
    write_dataset(plain_db_path, documents)
    plain_db = Database(plain_db_path)

    partition_build_times = []
    partitioned_db = None
    partitioned_path = None
    for repetition in range(args.partition_repetitions):
        candidate = workdir / f"partitioned_{size}_{repetition}.jsonl"
        write_dataset(str(candidate), documents)
        candidate_db = Database(str(candidate))
        partition_build_times.append(
            time_once(
                lambda: candidate_db.enable_partitioning(
                    "id",
                    partition_count=args.partition_count,
                )
            )
        )
        if repetition == 0:
            partitioned_db = candidate_db
            partitioned_path = str(candidate)
        else:
            remove_database_files(str(candidate))

    partition_bytes = sum(
        os.path.getsize(path)
        for path in partitioned_db.partitions.values()
    )

    plain_db.create_index("id")
    partitioned_db.create_index("id")

    partition_summary = summarize(partition_build_times)
    print(
        f"\n=== {size} documents, {args.partition_count} partitions on id ==="
    )
    print(
        f"  partition build {partition_summary['median']:>10.2f} ms | "
        f"données réparties={partition_bytes} octets"
    )
    rows.append({
        **base_row, "documents": size, "partition_field": "id",
        "partition_count": args.partition_count,
        "scenario": "partition_build", "key_scenario": "",
        "first_match_pos": "", "mode": "partitioned",
        "median_ms": round(partition_summary["median"], 6),
        "p90_ms": round(partition_summary["p90"], 6),
        "min_ms": round(partition_summary["min"], 6),
        "partition_bytes": partition_bytes,
    })

    for scenario, value, position in pick_keys(documents, "id", rng):
        expected = plain_db.read(value)
        obtained = partitioned_db.read(value)
        if scenario == "miss":
            if expected is not None or obtained is not None:
                raise RuntimeError(f"id={value!r} should be absent")
        elif expected is None or obtained != expected:
            raise RuntimeError(f"Partitioned read differs for id={value!r}")

        plain_time, partitioned_time = bench_pair(
            lambda: plain_db.read(value),
            lambda: partitioned_db.read(value),
            args.repetitions,
            args.warmup,
        )
        plain_stats = counted(lambda: plain_db.read(value))
        partitioned_stats = counted(lambda: partitioned_db.read(value))
        speedup = (
            plain_time["median"] / partitioned_time["median"]
            if partitioned_time["median"] > 0 else 0
        )
        print(
            f"  read id {scenario:<7} "
            f"sans partition {plain_time['median']:>9.4f} ms "
            f"({plain_stats['lines_read']} lignes) | "
            f"partitionné {partitioned_time['median']:>9.4f} ms "
            f"({partitioned_stats['lines_read']} lignes) | x{speedup:.1f}"
        )

        for mode, timing, stats in (
            ("plain", plain_time, plain_stats),
            ("partitioned", partitioned_time, partitioned_stats),
        ):
            rows.append({
                **base_row, "documents": size, "partition_field": "id",
                "partition_count": args.partition_count,
                "scenario": "read", "key_scenario": scenario,
                "first_match_pos": position, "mode": mode,
                "median_ms": round(timing["median"], 6),
                "p90_ms": round(timing["p90"], 6),
                "min_ms": round(timing["min"], 6), **stats,
            })

    source_paths = {
        "plain": plain_db_path,
        "partitioned": partitioned_path,
    }
    copy_dirs = {
        mode: workdir / f"partition_insert_{size}_{mode}"
        for mode in source_paths
    }

    def fresh_copy(mode):
        return copy_database(source_paths[mode], copy_dirs[mode])

    template = documents[len(documents) // 2]

    def new_document(repetition):
        document = dict(template)
        document["id"] = f"benchmark:{repetition}"
        return document

    insert_times = {"plain": [], "partitioned": []}
    for repetition in range(args.insert_repetitions):
        modes = (
            ("plain", "partitioned")
            if repetition % 2 == 0
            else ("partitioned", "plain")
        )
        for mode in modes:
            db = fresh_copy(mode)
            document = new_document(repetition)
            insert_times[mode].append(
                time_once(lambda: db.create(document))
            )
            if db.read(document["id"]) != document:
                raise RuntimeError(f"Document inséré introuvable ({mode})")

    insert_stats = {}
    for mode in insert_times:
        db = fresh_copy(mode)
        document = new_document(args.insert_repetitions)
        insert_stats[mode] = counted(lambda: db.create(document))
        if db.read(document["id"]) != document:
            raise RuntimeError(f"Document inséré introuvable ({mode})")
        shutil.rmtree(copy_dirs[mode], ignore_errors=True)

    for mode in insert_times:
        summary = summarize(insert_times[mode])
        print(
            f"  insert {mode:<11} {summary['median']:>9.2f} ms | "
            f"lignes lues={insert_stats[mode]['lines_read']}, "
            f"octets écrits={insert_stats[mode]['bytes_written']}"
        )
        rows.append({
            **base_row, "documents": size, "partition_field": "id",
            "partition_count": args.partition_count,
            "scenario": "insert", "key_scenario": "",
            "first_match_pos": "", "mode": mode,
            "median_ms": round(summary["median"], 6),
            "p90_ms": round(summary["p90"], 6),
            "min_ms": round(summary["min"], 6),
            **insert_stats[mode],
        })

    shutil.rmtree(copy_dirs["plain"], ignore_errors=True)
    shutil.rmtree(copy_dirs["partitioned"], ignore_errors=True)
    remove_database_files(plain_db_path)
    remove_database_files(partitioned_path)
    return rows


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Compare les performances de lecture et d'insertion avec et "
            "sans partitionnement par hash."
        )
    )
    parser.add_argument("files", nargs="+", help="fichiers XML à mesurer")
    parser.add_argument(
        "--sizes", type=int, nargs="+", default=[100, 1000, 10000, 100000]
    )
    parser.add_argument("--partition-count", type=int, default=8)
    parser.add_argument("--repetitions", type=int, default=31)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--insert-repetitions", type=int, default=7)
    parser.add_argument("--partition-repetitions", type=int, default=3)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workdir", default="data-test")
    parser.add_argument(
        "--output", default="results/benchmark_partitioning.csv"
    )
    args = parser.parse_args()

    if args.partition_count < 1:
        parser.error("--partition-count must be a positive integer")
    if args.partition_repetitions < 1:
        parser.error("--partition-repetitions must be positive")
    if any(size < 1 for size in args.sizes):
        parser.error("--sizes must contain positive integers")

    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)

    documents = load_documents(args.files, max(args.sizes))
    if not documents:
        print("Aucun document lu.", file=sys.stderr)
        return 1
    if any(document.get("id") is None for document in documents):
        parser.error("All documents must have a non-null id for partitioning")

    sizes = sorted({min(size, len(documents)) for size in args.sizes})
    print(f"Python {platform.python_version()} on {platform.platform()}")
    print(f"{len(documents)} documents chargés ; champ de partition : id")

    base_row = {
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    all_rows = []
    for size in sizes:
        all_rows.extend(
            benchmark_size(
                size,
                documents[:size],
                args,
                workdir,
                base_row,
            )
        )

    columns = (
        ["python", "platform", "documents", "partition_field",
         "index_field",
         "partition_count", "scenario", "key_scenario",
         "first_match_pos", "mode", "median_ms", "p90_ms", "min_ms",
         "partition_bytes"]
        + Stats.FIELDS
    )
    with open(args.output, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=columns, delimiter=";", restval="")
        writer.writeheader()
        writer.writerows(all_rows)

    print(f"\nRésultats enregistrés dans {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import contextlib
import csv
import gc
import glob
import io
import json
import math
import os
import platform
import random
import shutil
import statistics
import sys
import time
from pathlib import Path

SCRIPTS_DIRECTORY = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIRECTORY))

import database
from database import Database
from import_xml import iter_documents


# ------------------------------------------------------------
#  Instrumentation des entrées/sorties
# ------------------------------------------------------------

class Stats:
    FIELDS = [
        "opens_read", "opens_write",
        "lines_read", "bytes_read", "seeks",
        "write_calls", "bytes_written",
        "comparisons",
    ]

    def __init__(self):
        self.reset()

    def reset(self):
        for name in self.FIELDS:
            setattr(self, name, 0)

    def snapshot(self):
        return {name: getattr(self, name) for name in self.FIELDS}


STATS = Stats()


class CountingFile:
    def __init__(self, raw, binary):
        self._raw = raw
        self._binary = binary

    def _size(self, data):
        return len(data) if self._binary else len(data.encode("utf-8"))

    def __enter__(self):
        self._raw.__enter__()
        return self

    def __exit__(self, *args):
        return self._raw.__exit__(*args)

    def __iter__(self):
        for line in self._raw:
            STATS.lines_read += 1
            STATS.bytes_read += self._size(line)
            yield line

    def readline(self, *args):
        line = self._raw.readline(*args)
        if line:
            STATS.lines_read += 1
            STATS.bytes_read += self._size(line)
        return line

    def read(self, *args):
        data = self._raw.read(*args)
        STATS.bytes_read += self._size(data)
        return data

    def write(self, data):
        STATS.write_calls += 1
        STATS.bytes_written += self._size(data)
        return self._raw.write(data)

    def seek(self, *args):
        STATS.seeks += 1
        return self._raw.seek(*args)

    def __getattr__(self, name):
        return getattr(self._raw, name)


def counting_open(path, mode="r", *args, **kwargs):
    raw = open(path, mode, *args, **kwargs)
    if "w" in mode or "a" in mode or "+" in mode:
        STATS.opens_write += 1
    else:
        STATS.opens_read += 1
    return CountingFile(raw, binary="b" in mode)


def counted(function):
    """Exécute function() avec instrumentation et renvoie les compteurs."""
    STATS.reset()
    original_compare = database.BTree._compare

    def counting_compare(a, b):
        STATS.comparisons += 1
        return original_compare(a, b)

    database.open = counting_open
    database.BTree._compare = staticmethod(counting_compare)
    try:
        function()
    finally:
        vars(database).pop("open", None)
        database.BTree._compare = staticmethod(original_compare)
    return STATS.snapshot()


# ------------------------------------------------------------
#  Mesure du temps
# ------------------------------------------------------------

def summarize(samples):
    ordered = sorted(samples)
    p90 = ordered[min(len(ordered) - 1, math.ceil(0.9 * len(ordered)) - 1)]
    return {
        "median": statistics.median(ordered),
        "p90": p90,
        "min": ordered[0],
    }


def bench_pair(function_plain, function_indexed, repetitions, warmup):
    """Alterne sans index / avec index à chaque répétition (temps en ms)."""
    for _ in range(warmup):
        function_plain()
        function_indexed()

    plain, indexed = [], []
    gc.collect()
    gc.disable()
    try:
        for i in range(repetitions):
            order = ((function_plain, plain), (function_indexed, indexed))
            if i % 2:
                order = order[::-1]
            for function, bucket in order:
                start = time.perf_counter_ns()
                function()
                bucket.append((time.perf_counter_ns() - start) / 1e6)
    finally:
        gc.enable()
    return summarize(plain), summarize(indexed)


def time_once(function):
    gc.collect()
    gc.disable()
    try:
        start = time.perf_counter_ns()
        function()
        return (time.perf_counter_ns() - start) / 1e6
    finally:
        gc.enable()


# ------------------------------------------------------------
#  Données
# ------------------------------------------------------------

def load_documents(files, limit):
    documents, seen = [], set()
    for path in files:
        for document in iter_documents(path):
            if document["id"] in seen:
                raise ValueError(f"Identifiant en double : {document['id']}")
            seen.add(document["id"])
            documents.append(document)
            if len(documents) >= limit:
                return documents
    return documents


def write_dataset(path, documents):
    """Même format que Database.create : une ligne JSON par document."""
    for leftover in glob.glob(path + "*"):
        os.remove(leftover)
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        for document in documents:
            file.write(json.dumps(document, ensure_ascii=False) + "\n")


def pick_keys(documents, field, rng):
    """Clés cherchées : début, milieu, fin, aléatoire, absente."""
    values = [d[field] for d in documents if field in d]
    if not values:
        return []

    first_position = {}
    for position, document in enumerate(documents):
        if field in document:
            first_position.setdefault(document[field], position)

    picks = [
        ("first", values[0]),
        ("middle", values[len(values) // 2]),
        ("last", values[-1]),
        ("random", rng.choice(values)),
    ]
    keys = [(name, value, first_position[value]) for name, value in picks]

    sample = values[0]
    if isinstance(sample, bool):
        missing = None
    elif isinstance(sample, int):
        missing = -1
    elif isinstance(sample, str):
        missing = "__absent__"
    else:
        missing = None
    if missing is not None and missing not in first_position:
        keys.append(("miss", missing, None))
    return keys


# ------------------------------------------------------------
#  Benchmark d'une taille
# ------------------------------------------------------------

def silent(function):
    with contextlib.redirect_stdout(io.StringIO()):
        return function()


def benchmark_size(size, documents, fields, args, workdir, base_row):
    rows = []
    rng = random.Random(args.seed + size)
    plain_path = str(workdir / f"plain_{size}.jsonl")
    indexed_path = str(workdir / f"indexed_{size}.jsonl")

    write_dataset(plain_path, documents)
    write_dataset(indexed_path, documents)
    plain_db = Database(plain_path)
    indexed_db = Database(indexed_path)

    print(f"\n=== {size} documents ===")

    # Création des index (temps, E/S, taille du fichier d'index)
    for field in fields:
        times = [
            time_once(lambda: silent(lambda: indexed_db.create_index(field)))
            for _ in range(args.index_repetitions)
        ]
        stats = counted(lambda: silent(lambda: indexed_db.create_index(field)))
        index_bytes = os.path.getsize(indexed_db._index_filename(field))
        summary = summarize(times)
        print(
            f"  index {field:<8} {summary['median']:>10.2f} ms | "
            f"lignes lues={stats['lines_read']}, "
            f"octets écrits={stats['bytes_written']}, "
            f"fichier d'index={index_bytes} o"
        )
        rows.append({
            **base_row, "documents": size, "field": field,
            "scenario": "index_build", "mode": "indexed",
            "median_ms": round(summary["median"], 6),
            "p90_ms": round(summary["p90"], 6),
            "min_ms": round(summary["min"], 6),
            "index_bytes": index_bytes, **stats,
        })

    # Recherches : sans index / avec index, en alternance
    for field in fields:
        for scenario, value, position in pick_keys(documents, field, rng):

            # Vérification des résultats avant de mesurer
            expected = plain_db.read(value, field)
            obtained = indexed_db.read(value, field)
            if scenario == "miss":
                if expected is not None or obtained is not None:
                    raise RuntimeError(f"{field}={value!r} devrait être absent")
            else:
                if expected is None or expected.get(field) != value:
                    raise RuntimeError(f"Lecture sans index incorrecte : {field}={value!r}")
                if obtained != expected:
                    raise RuntimeError(
                        f"Résultats différents pour {field}={value!r} :\n"
                        f"  sans index : {expected}\n  avec index : {obtained}"
                    )

            plain_time, indexed_time = bench_pair(
                lambda: plain_db.read(value, field),
                lambda: indexed_db.read(value, field),
                args.repetitions, args.warmup,
            )
            plain_stats = counted(lambda: plain_db.read(value, field))
            indexed_stats = counted(lambda: indexed_db.read(value, field))

            speedup = plain_time["median"] / indexed_time["median"] if indexed_time["median"] > 0 else 0
            print(
                f"  {field:<8} {scenario:<7} "
                f"sans index {plain_time['median']:>10.4f} ms ({plain_stats['lines_read']} lignes) | "
                f"index {indexed_time['median']:>9.4f} ms ({indexed_stats['lines_read']} ligne(s), "
                f"{indexed_stats['comparisons']} cmp) | x{speedup:.1f}"
            )

            for mode, timing, stats in (
                ("plain", plain_time, plain_stats),
                ("indexed", indexed_time, indexed_stats),
            ):
                rows.append({
                    **base_row, "documents": size, "field": field,
                    "scenario": scenario, "first_match_pos": position,
                    "mode": mode,
                    "median_ms": round(timing["median"], 6),
                    "p90_ms": round(timing["p90"], 6),
                    "min_ms": round(timing["min"], 6), **stats,
                })

    # Insertion : copie fraîche de la base à chaque répétition
    template = documents[len(documents) // 2]
    source_paths = {"plain": plain_path, "indexed": indexed_path}
    copy_dirs = {
        mode: workdir / f"insert_copy_{size}_{mode}"
        for mode in source_paths
    }

    def fresh_copy(mode):
        copy_dir = copy_dirs[mode]
        shutil.rmtree(copy_dir, ignore_errors=True)
        copy_dir.mkdir(parents=True)
        for path in glob.glob(source_paths[mode] + "*"):
            shutil.copy(path, copy_dir)
        base_name = os.path.basename(source_paths[mode])
        return Database(str(copy_dir / base_name))

    def new_document(i):
        document = dict(template)
        document["id"] = f"bench:{i}"
        return document

    times = {"plain": [], "indexed": []}
    for i in range(args.insert_repetitions):
        modes = ("plain", "indexed") if i % 2 == 0 else ("indexed", "plain")
        for mode in modes:
            db, document = fresh_copy(mode), new_document(i)
            times[mode].append(time_once(lambda: db.create(document)))
            if db.read(document["id"]) != document:
                raise RuntimeError(f"Le document inséré n'est pas retrouvé ({mode})")

    stats = {}
    for mode in times:
        db = fresh_copy(mode)
        document = new_document(args.insert_repetitions)
        stats[mode] = counted(lambda: db.create(document))
        shutil.rmtree(copy_dirs[mode], ignore_errors=True)

    for mode in times:
        summary = summarize(times[mode])
        print(
            f"  insert {mode:<7} {summary['median']:>10.2f} ms | "
            f"lignes lues={stats[mode]['lines_read']}, "
            f"octets écrits={stats[mode]['bytes_written']}, "
            f"fichiers écrits={stats[mode]['opens_write']}"
        )
        rows.append({
            **base_row, "documents": size, "field": ",".join(fields),
            "scenario": "insert", "mode": mode,
            "median_ms": round(summary["median"], 6),
            "p90_ms": round(summary["p90"], 6),
            "min_ms": round(summary["min"], 6), **stats[mode],
        })
    return rows


# ------------------------------------------------------------
#  Programme principal
# ------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Compare les performances avec et sans index B-tree."
    )
    parser.add_argument("files", nargs="+", help="fichiers XML, par exemple badge.xml")
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 10000, 100000])
    parser.add_argument("--fields", nargs="+", default=["UserId", "Name", "Class"],
                        help="champs à indexer et à chercher (id est toujours inclus)")
    parser.add_argument("--repetitions", type=int, default=31)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--index-repetitions", type=int, default=3)
    parser.add_argument("--insert-repetitions", type=int, default=7)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workdir", default="data-test")
    parser.add_argument("--output", default="results/benchmark_index.csv")
    args = parser.parse_args()

    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)

    documents = load_documents(args.files, max(args.sizes))
    if not documents:
        print("Aucun document lu.", file=sys.stderr)
        return 1

    sizes = sorted({min(size, len(documents)) for size in args.sizes})
    present = {name for document in documents for name in document}
    fields = ["id"]
    for field in args.fields:
        if field == "id":
            continue
        if field in present:
            fields.append(field)
        else:
            print(f"Champ ignoré (absent des documents) : {field}")

    print(f"Python {platform.python_version()} sur {platform.platform()}")
    print(f"{len(documents)} documents chargés, champs testés : {fields}")

    base_row = {
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    all_rows = []
    for size in sizes:
        all_rows.extend(
            benchmark_size(size, documents[:size], fields, args, workdir, base_row)
        )

    columns = (
        ["python", "platform", "documents", "field", "scenario",
         "first_match_pos", "mode", "median_ms", "p90_ms", "min_ms", "index_bytes"]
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
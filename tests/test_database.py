import json
import os
import sys
import tempfile
import unittest

SRC_DIRECTORY = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src")
)
sys.path.insert(0, SRC_DIRECTORY)

from database import Database


class DatabaseCrudTest(unittest.TestCase):

    def test_partitioning_uses_deterministic_hash_routing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "users.jsonl")
            db = Database(path)
            db.enable_partitioning("group", partition_count=8)
            documents_by_partition = {
                1: {"id": 1, "group": "north"},
                3: {"id": 2, "group": "south"},
                0: {"id": 3, "group": "east"},
            }

            for document in documents_by_partition.values():
                db.create(document)

            for partition_id, expected_document in documents_by_partition.items():
                with open(
                    db.partitions[partition_id],
                    "r",
                    encoding="utf-8",
                ) as file:
                    self.assertEqual(
                        [json.loads(line) for line in file],
                        [expected_document],
                    )

            reloaded = Database(path)
            self.assertEqual(reloaded.partition_strategy, "hash")
            self.assertEqual(reloaded._get_partition_id("north"), 1)

    def test_create_many_writes_documents_and_updates_indexes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "users.jsonl")
            db = Database(path)
            db.enable_partitioning("id", partition_count=4)
            db.create_index("id")
            db.create_index("name")
            documents = [
                {"id": f"badge:{value}", "name": f"user-{value}"}
                for value in range(10)
            ]

            self.assertEqual(db.create_many(documents), len(documents))
            for document in documents:
                self.assertEqual(db.read(document["id"]), document)

            duplicate = {"id": "badge:new", "name": "Duplicate"}
            with self.assertRaisesRegex(ValueError, "Duplicate document id"):
                db.create_many([duplicate, duplicate])
            with self.assertRaisesRegex(ValueError, "already exists"):
                db.create_many([documents[0]])
            self.assertEqual(
                db.create_many(documents, skip_existing=True),
                0,
            )
            with self.assertRaisesRegex(ValueError, "already exists"):
                db.create_many(
                    [{"id": documents[0]["id"], "name": "Different"}],
                    skip_existing=True,
                )

            reloaded = Database(path)
            self.assertEqual(reloaded.read("badge:9"), documents[9])
            self.assertEqual(
                reloaded.read("user-0", field="name"),
                documents[0],
            )

    def test_crud_without_indexes(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(os.path.join(directory, "users.jsonl"))
            alice = {"id": 1, "name": "Alice", "age": 25}

            db.create(alice)

            self.assertEqual(db.read(1), alice)
            self.assertEqual(db.read("Alice", field="name"), alice)

            self.assertTrue(db.update(1, {"name": "Alicia", "age": 26}))
            updated = {"id": 1, "name": "Alicia", "age": 26}
            self.assertEqual(db.read(1), updated)
            self.assertIsNone(db.read("Alice", field="name"))

            self.assertTrue(db.delete(1))
            self.assertIsNone(db.read(1))

    def test_create_and_mutations_reject_invalid_or_missing_documents(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(os.path.join(directory, "users.jsonl"))
            document = {"id": 1, "name": "Alice"}
            db.create(document)

            with self.assertRaisesRegex(ValueError, "must have an id"):
                db.create({"name": "Missing ID"})
            with self.assertRaisesRegex(ValueError, "already exists"):
                db.create(document)
            with self.assertRaisesRegex(ValueError, "cannot be modified"):
                db.update(1, {"id": 2})

            self.assertFalse(db.update(999, {"name": "Nobody"}))
            self.assertFalse(db.delete(999))
            self.assertEqual(db.read(1), document)

    def test_partitioned_reads_scan_all_partitions_without_indexes(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(os.path.join(directory, "users.jsonl"))
            db.enable_partitioning("group", partition_count=2)
            documents = [
                {"id": 1, "group": "north", "name": "Alice"},
                {"id": 2, "group": "south", "name": "Bob"},
            ]

            for document in documents:
                db.create(document)

            for document in documents:
                self.assertEqual(db.read(document["id"]), document)
                self.assertEqual(
                    db.read(document["name"], field="name"),
                    document,
                )
            self.assertIsNone(db.read("Unknown", field="name"))

    def test_partitioned_update_moves_document_and_rebuilds_indexes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "users.jsonl")
            db = Database(path)
            db.enable_partitioning("group", partition_count=2)

            groups_by_partition = {}
            for value in range(100):
                partition_id = db._get_partition_id(value)
                groups_by_partition.setdefault(partition_id, value)
                if len(groups_by_partition) == 2:
                    break

            first_group = groups_by_partition[0]
            second_group = groups_by_partition[1]
            document = {
                "id": 1,
                "group": first_group,
                "name": "Alice",
            }
            db.create(document)
            db.create_index("id")
            db.create_index("name")

            self.assertTrue(db.update(
                1,
                {"group": second_group, "name": "Alicia"},
            ))
            updated = {
                "id": 1,
                "group": second_group,
                "name": "Alicia",
            }
            self.assertEqual(db.read(1), updated)
            self.assertIsNone(db.read("Alice", field="name"))
            self.assertEqual(db.read("Alicia", field="name"), updated)

            reloaded = Database(path)
            self.assertEqual(reloaded.read(1), updated)
            self.assertEqual(reloaded.read("Alicia", field="name"), updated)
            self.assertTrue(reloaded.delete(1))
            self.assertIsNone(reloaded.read(1))


if __name__ == "__main__":
    unittest.main()

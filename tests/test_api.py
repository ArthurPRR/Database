import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

SRC_DIRECTORY = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src")
)
sys.path.insert(0, SRC_DIRECTORY)

import main
from main import create_app


class DatabaseApiTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, "users.jsonl")
        self.client = TestClient(create_app(self.path))

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def test_replication_timeout_is_configurable(self):
        response = Mock()
        response.status = 200
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, {"REPLICATION_TIMEOUT_SECONDS": "17"}):
            with patch("main.urlopen", return_value=response) as urlopen:
                main._replicate_to_replicas(
                    ["http://replica:8000"],
                    "token",
                    {"operation": "delete", "id": 1},
                )

        self.assertEqual(urlopen.call_args.kwargs["timeout"], 17.0)

    def test_health_and_document_crud(self):
        self.assertEqual(
            self.client.get("/health").json(),
            {
                "status": "ok",
                "role": "primary",
                "replica_count": 0,
                "partition_field": None,
                "partition_count": None,
            },
        )

        created = {"id": 1, "name": "Alice"}
        response = self.client.post("/documents", json=created)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), created)
        self.assertEqual(response.headers["location"], "/documents/1")

        self.assertEqual(self.client.get("/documents/1").json(), created)

        updated = {"id": 1, "name": "Alicia"}
        response = self.client.patch("/documents/1", json={"name": "Alicia"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), updated)

        response = self.client.delete("/documents/1")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.client.get("/documents/1").status_code, 404)

    def test_errors_for_invalid_and_missing_documents(self):
        self.assertEqual(
            self.client.post("/documents", json={"name": "No ID"}).status_code,
            400,
        )

        document = {"id": 1, "name": "Alice"}
        self.assertEqual(
            self.client.post("/documents", json=document).status_code,
            201,
        )
        self.assertEqual(
            self.client.post("/documents", json=document).status_code,
            409,
        )
        self.assertEqual(
            self.client.patch("/documents/1", json={"id": 2}).status_code,
            400,
        )
        self.assertEqual(
            self.client.patch("/documents/999", json={"name": "Nobody"}).status_code,
            404,
        )
        self.assertEqual(self.client.delete("/documents/999").status_code, 404)
        self.assertEqual(self.client.get("/documents/999").status_code, 404)

    def test_string_id_location_can_be_used_to_read_document(self):
        document = {"id": "alice-1", "name": "Alice"}
        response = self.client.post("/documents", json=document)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            self.client.get(response.headers["location"]).json(),
            document,
        )

    def test_data_survives_api_recreation(self):
        document = {"id": 1, "name": "Alice"}
        self.assertEqual(
            self.client.post("/documents", json=document).status_code,
            201,
        )
        self.client.close()
        self.client = TestClient(create_app(self.path))

        self.assertEqual(self.client.get("/documents/1").json(), document)

    def test_partitioning_is_enabled_from_configuration(self):
        client = TestClient(
            create_app(
                self.path,
                partition_field="id",
                partition_count=4,
            )
        )
        try:
            response = client.post(
                "/documents",
                json={"id": "badge:1", "Name": "Autobiographer"},
            )
            self.assertEqual(response.status_code, 201)
            self.assertEqual(
                client.get("/health").json()["partition_count"],
                4,
            )
        finally:
            client.close()

        from database import Database

        db = Database(self.path)
        self.assertEqual(db.partition_field, "id")
        self.assertEqual(db.partition_count, 4)
        self.assertEqual(db.read("badge:1")["Name"], "Autobiographer")
        self.assertIn("id", db.indexes)

    def test_batch_create_persists_documents_and_replicates_once(self):
        client = TestClient(
            create_app(
                self.path,
                replica_urls=["http://replica1:8000", "http://replica2:8000"],
                replication_token="test-token",
                partition_field="id",
                partition_count=4,
            )
        )
        documents = [
            {"id": f"badge:{value}", "Name": f"Badge {value}"}
            for value in range(3)
        ]
        try:
            with patch("main._replicate_to_replicas") as replicate:
                response = client.post("/documents/batch", json=documents)

            self.assertEqual(response.status_code, 201)
            self.assertEqual(
                response.json(),
                {"created": 3, "skipped": 0},
            )
            replicate.assert_called_once_with(
                ["http://replica1:8000", "http://replica2:8000"],
                "test-token",
                {"operation": "batch", "documents": documents},
            )
            for document in documents:
                self.assertEqual(
                    client.get(
                        f"/documents/{document['id'].replace(':', '%3A')}"
                    ).json(),
                    document,
                )

            duplicate_response = client.post(
                "/documents/batch",
                json=[documents[0], {"id": "badge:3", "Name": "New"}],
            )
            self.assertEqual(duplicate_response.status_code, 409)
            self.assertEqual(
                client.get("/documents/badge%3A3").status_code,
                404,
            )
            with patch("main._replicate_to_replicas") as replicate:
                skipped_response = client.post(
                    "/documents/batch?skip_existing=true",
                    json=documents,
                )
            self.assertEqual(skipped_response.status_code, 201)
            self.assertEqual(
                skipped_response.json(),
                {"created": 0, "skipped": 3},
            )
            replicate.assert_called_once_with(
                ["http://replica1:8000", "http://replica2:8000"],
                "test-token",
                {"operation": "batch", "documents": documents},
            )
        finally:
            client.close()

    def test_replica_applies_batch_replication_idempotently(self):
        client = TestClient(
            create_app(
                self.path,
                role="replica",
                replication_token="test-token",
                partition_field="id",
                partition_count=4,
            )
        )
        headers = {"X-Replication-Token": "test-token"}
        documents = [
            {"id": "badge:1", "Name": "One"},
            {"id": "badge:2", "Name": "Two"},
        ]
        try:
            for _ in range(2):
                response = client.post(
                    "/internal/replicate",
                    json={"operation": "batch", "documents": documents},
                    headers=headers,
                )
                self.assertEqual(response.status_code, 200)

            self.assertEqual(
                client.get("/documents/badge%3A1").json(),
                documents[0],
            )
            self.assertEqual(
                client.get("/documents/badge%3A2").json(),
                documents[1],
            )
        finally:
            client.close()

    def test_primary_synchronously_replicates_crud_operations(self):
        client = TestClient(
            create_app(
                self.path,
                replica_urls=["http://replica1:8000", "http://replica2:8000"],
                replication_token="test-token",
            )
        )
        try:
            with patch("main._replicate_to_replicas") as replicate:
                document = {"id": 7, "name": "Alice"}
                self.assertEqual(
                    client.post("/documents", json=document).status_code,
                    201,
                )
                replicate.assert_called_once_with(
                    ["http://replica1:8000", "http://replica2:8000"],
                    "test-token",
                    {"operation": "put", "document": document},
                )

                replicate.reset_mock()
                self.assertEqual(
                    client.patch(
                        "/documents/7",
                        json={"name": "Alicia"},
                    ).status_code,
                    200,
                )
                replicate.assert_called_once_with(
                    ["http://replica1:8000", "http://replica2:8000"],
                    "test-token",
                    {
                        "operation": "put",
                        "document": {"id": 7, "name": "Alicia"},
                    },
                )

                replicate.reset_mock()
                self.assertEqual(client.delete("/documents/7").status_code, 204)
                replicate.assert_called_once_with(
                    ["http://replica1:8000", "http://replica2:8000"],
                    "test-token",
                    {"operation": "delete", "id": 7},
                )
        finally:
            client.close()

    def test_replica_accepts_authenticated_updates_but_rejects_public_writes(self):
        client = TestClient(
            create_app(
                self.path,
                role="replica",
                replication_token="test-token",
            )
        )
        try:
            operation = {
                "operation": "put",
                "document": {"id": 8, "name": "Alice"},
            }
            self.assertEqual(
                client.post("/internal/replicate", json=operation).status_code,
                401,
            )

            headers = {"X-Replication-Token": "test-token"}
            self.assertEqual(
                client.post(
                    "/internal/replicate",
                    json=operation,
                    headers=headers,
                ).status_code,
                200,
            )
            self.assertEqual(
                client.post(
                    "/internal/replicate",
                    json=operation,
                    headers=headers,
                ).status_code,
                200,
            )
            self.assertEqual(
                client.get("/documents/8").json(),
                {"id": 8, "name": "Alice"},
            )
            self.assertEqual(
                client.post(
                    "/documents",
                    json={"id": 9, "name": "Blocked"},
                ).status_code,
                403,
            )
            self.assertEqual(client.delete("/documents/8").status_code, 403)

            self.assertEqual(
                client.post(
                    "/internal/replicate",
                    json={"operation": "delete", "id": 8},
                    headers=headers,
                ).status_code,
                200,
            )
            self.assertEqual(client.get("/documents/8").status_code, 404)
        finally:
            client.close()

    def test_primary_reports_failed_replication(self):
        client = TestClient(
            create_app(
                self.path,
                replica_urls=["http://unavailable:8000"],
                replication_token="test-token",
            )
        )
        try:
            with patch(
                "main._replicate_to_replicas",
                side_effect=main.ReplicationUnavailable(
                    "http://unavailable:8000: connection refused"
                ),
            ):
                response = client.post(
                    "/documents",
                    json={"id": 10, "name": "Needs reconciliation"},
                )

            self.assertEqual(response.status_code, 503)
            self.assertIn("local write may have been applied", response.json()["detail"])
            self.assertEqual(
                client.get("/documents/10").json(),
                {"id": 10, "name": "Needs reconciliation"},
            )
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()

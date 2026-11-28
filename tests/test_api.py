import os
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

SRC_DIRECTORY = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src")
)
sys.path.insert(0, SRC_DIRECTORY)

from main import create_app


class DatabaseApiTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, "users.jsonl")
        self.client = TestClient(create_app(self.path))

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def test_health_and_document_crud(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})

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


if __name__ == "__main__":
    unittest.main()

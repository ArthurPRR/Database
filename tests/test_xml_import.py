import json
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS_DIRECTORY = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "scripts")
)
sys.path.insert(0, SCRIPTS_DIRECTORY)

from import_xml import (
    import_file,
    iter_documents,
    kubernetes_port_forward,
    post_batch,
)


class XmlImportTest(unittest.TestCase):

    def test_iter_documents_converts_rows_and_namespaces_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "badge.xml")
            with open(path, "w", encoding="utf-8") as file:
                file.write(
                    "<badges>"
                    '<row Id="1" UserId="1" Name="Autobiographer" '
                    'Date="2011-11-30T18:10:25.763" Class="3" '
                    'TagBased="False" />'
                    "</badges>"
                )

            self.assertEqual(
                list(iter_documents(path)),
                [
                    {
                        "id": "badge:1",
                        "source": "badge",
                        "xml_id": 1,
                        "UserId": 1,
                        "Name": "Autobiographer",
                        "Date": "2011-11-30T18:10:25.763",
                        "Class": 3,
                        "TagBased": False,
                    }
                ],
            )

    def test_iter_documents_rejects_rows_without_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "badge.xml")
            with open(path, "w", encoding="utf-8") as file:
                file.write('<badges><row Name="Missing ID" /></badges>')

            with self.assertRaisesRegex(ValueError, "missing its Id"):
                list(iter_documents(path))

    def test_post_batch_sends_json_to_batch_endpoint(self):
        response = Mock()
        response.status = 201
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock(return_value=response)
        documents = [
            {"id": "badge:1", "Name": "Autobiographer"},
            {"id": "badge:2", "Name": "Autobiographer"},
        ]

        post_batch(documents, "http://localhost:8000/", opener=opener)

        request = opener.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://localhost:8000/documents/batch",
        )
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            documents,
        )

    def test_post_batch_can_skip_already_imported_documents(self):
        response = Mock()
        response.status = 201
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock(return_value=response)

        post_batch(
            [{"id": "badge:1"}],
            "http://localhost:8000",
            skip_existing=True,
            opener=opener,
        )

        request = opener.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://localhost:8000/documents/batch?skip_existing=true",
        )

    def test_import_file_sends_chunks_and_reports_total(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "badge.xml")
            with open(path, "w", encoding="utf-8") as file:
                file.write(
                    "<badges>"
                    '<row Id="1" />'
                    '<row Id="2" />'
                    '<row Id="3" />'
                    "</badges>"
                )

            batches = []
            imported = import_file(
                path,
                "http://localhost:8000",
                batch_size=2,
                post=lambda batch, url: batches.append((list(batch), url)),
            )

        self.assertEqual(imported, 3)
        self.assertEqual([len(batch) for batch, _ in batches], [2, 1])
        self.assertTrue(all(url == "http://localhost:8000" for _, url in batches))

    def test_kubernetes_port_forward_is_closed_when_import_fails(self):
        process = Mock()
        process.poll.return_value = None

        with (
            patch("import_xml.shutil.which", return_value="/usr/bin/kubectl"),
            patch("import_xml.subprocess.Popen", return_value=process) as popen,
            patch("import_xml._wait_for_primary_api") as wait_for_api,
        ):
            with self.assertRaisesRegex(RuntimeError, "import failed"):
                with kubernetes_port_forward(
                    "jsonl-db",
                    "database-primary",
                    local_port=18_000,
                ) as api_url:
                    self.assertEqual(api_url, "http://127.0.0.1:18000")
                    raise RuntimeError("import failed")

        popen.assert_called_once_with(
            [
                "kubectl",
                "port-forward",
                "--address",
                "127.0.0.1",
                "--namespace",
                "jsonl-db",
                "service/database-primary",
                "18000:8000",
            ]
        )
        wait_for_api.assert_called_once_with(process, "http://127.0.0.1:18000")
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)


if __name__ == "__main__":
    unittest.main()

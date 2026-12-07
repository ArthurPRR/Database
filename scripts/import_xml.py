import argparse
import json
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator


INTEGER_ATTRIBUTES = {"Id", "UserId", "Class"}
BOOLEAN_ATTRIBUTES = {"TagBased"}
DEFAULT_API_URL = "http://127.0.0.1:8000"
KUBERNETES_SERVICE_PORT = 8000
PORT_FORWARD_READY_TIMEOUT_SECONDS = 30


def _convert_attribute(name: str, value: str) -> Any:
    if name in INTEGER_ATTRIBUTES:
        try:
            return int(value)
        except ValueError as error:
            raise ValueError(
                f"Attribute {name!r} must contain an integer, got {value!r}"
            ) from error

    if name in BOOLEAN_ATTRIBUTES:
        normalized = value.casefold()
        if normalized not in {"true", "false"}:
            raise ValueError(
                f"Attribute {name!r} must be true or false, got {value!r}"
            )
        return normalized == "true"

    return value


def iter_documents(xml_path: str | Path) -> Iterator[dict[str, Any]]:
    path = Path(xml_path)
    source = path.stem

    elements = []
    for event, element in ET.iterparse(path, events=("start", "end")):
        if event == "start":
            elements.append(element)
            continue

        if element.tag.rsplit("}", 1)[-1].casefold() == "row":
            if "Id" not in element.attrib:
                raise ValueError(f"{path}: a <row> is missing its Id attribute")

            fields = {
                name: _convert_attribute(name, value)
                for name, value in element.attrib.items()
            }
            xml_id = fields.pop("Id")
            document = {
                "id": f"{source}:{xml_id}",
                "source": source,
                "xml_id": xml_id,
                **fields,
            }
            yield document
            element.clear()
            if len(elements) > 1:
                elements[-2].remove(element)

        elements.pop()


def post_batch(
    documents: list[dict[str, Any]],
    api_url: str,
    skip_existing: bool = False,
    opener: Callable[..., Any] | None = None,
) -> None:
    if not documents:
        return

    endpoint = f"{api_url.rstrip('/')}/documents/batch"
    if skip_existing:
        endpoint += "?skip_existing=true"

    request = urllib.request.Request(
        endpoint,
        data=json.dumps(documents, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    send = opener or urllib.request.urlopen

    try:
        with send(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(
                    f"API returned HTTP {response.status} for a batch "
                    f"of {len(documents)} documents"
                )
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"API returned HTTP {error.code} for a batch of "
            f"{len(documents)} documents: {detail}"
        ) from error
    except urllib.error.URLError as error:
        raise RuntimeError(
            f"Could not reach API at {api_url}: {error.reason}"
        ) from error


def import_file(
    xml_path: str | Path,
    api_url: str,
    batch_size: int,
    skip_existing: bool = False,
    post: Callable[..., Any] = post_batch,
) -> int:
    imported = 0
    next_progress = 50_000
    batch = []

    for document in iter_documents(xml_path):
        batch.append(document)
        if len(batch) == batch_size:
            if skip_existing:
                post(batch, api_url, skip_existing=True)
            else:
                post(batch, api_url)
            imported += len(batch)
            batch.clear()
            if imported >= next_progress:
                print(f"{xml_path}: processed {imported} row(s)")
                next_progress += 50_000

    if batch:
        if skip_existing:
            post(batch, api_url, skip_existing=True)
        else:
            post(batch, api_url)
        imported += len(batch)

    return imported


def _find_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as local_socket:
        local_socket.bind(("127.0.0.1", 0))
        return local_socket.getsockname()[1]


def _wait_for_primary_api(
    process: subprocess.Popen[Any],
    api_url: str,
) -> None:
    deadline = time.monotonic() + PORT_FORWARD_READY_TIMEOUT_SECONDS
    last_error: Exception | None = None

    while time.monotonic() < deadline:
        exit_code = process.poll()
        if exit_code is not None:
            raise RuntimeError(
                f"kubectl port-forward exited with status {exit_code}"
            )

        try:
            with urllib.request.urlopen(
                f"{api_url}/health",
                timeout=1,
            ) as response:
                health = json.loads(response.read().decode("utf-8"))
            if (
                not isinstance(health, dict)
                or health.get("status") != "ok"
                or health.get("role") != "primary"
            ):
                raise RuntimeError(
                    f"Kubernetes service is not a healthy primary: {health!r}"
                )
            return
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            UnicodeDecodeError,
        ) as error:
            last_error = error
            time.sleep(0.25)

    raise RuntimeError(
        "Timed out waiting for the Kubernetes primary API"
    ) from last_error


@contextmanager
def kubernetes_port_forward(
    namespace: str,
    service: str,
    local_port: int = 0,
) -> Iterator[str]:
    if shutil.which("kubectl") is None:
        raise RuntimeError("kubectl was not found on PATH")

    selected_port = local_port or _find_free_local_port()
    process = subprocess.Popen(
        [
            "kubectl",
            "port-forward",
            "--address",
            "127.0.0.1",
            "--namespace",
            namespace,
            f"service/{service}",
            f"{selected_port}:{KUBERNETES_SERVICE_PORT}",
        ]
    )
    api_url = f"http://127.0.0.1:{selected_port}"

    try:
        _wait_for_primary_api(process, api_url)
        print(f"Connected to Kubernetes primary at {api_url}")
        yield api_url
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _import_files(
    files: list[str],
    api_url: str,
    batch_size: int,
    skip_existing: bool,
) -> None:
    for xml_path in files:
        imported = import_file(
            xml_path,
            api_url,
            batch_size,
            skip_existing=skip_existing,
        )
        print(f"{xml_path}: processed {imported} row(s)")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import XML <row> elements into the JSONL database API."
    )
    parser.add_argument(
        "files",
        nargs="+",
        help="XML files to import, for example badge.xml",
    )
    parser.add_argument(
        "--api-url",
        help=f"Database primary URL (default: {DEFAULT_API_URL})",
    )
    parser.add_argument(
        "--kubernetes",
        action="store_true",
        help="Port-forward to the Kubernetes primary for the duration of the import",
    )
    parser.add_argument(
        "--namespace",
        default="jsonl-db",
        help="Kubernetes namespace (default: jsonl-db)",
    )
    parser.add_argument(
        "--service",
        default="database-primary",
        help="Kubernetes primary service (default: database-primary)",
    )
    parser.add_argument(
        "--port-forward-port",
        type=int,
        default=0,
        help="Local port for kubectl port-forward; 0 selects a free port",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=5000,
        help="Rows per API request, from 1 to 10000 (default: 5000)",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip rows already imported with identical contents",
    )
    arguments = parser.parse_args()

    if not 1 <= arguments.batch_size <= 10_000:
        parser.error("--batch-size must be between 1 and 10000")
    if not 0 <= arguments.port_forward_port <= 65_535:
        parser.error("--port-forward-port must be between 0 and 65535")
    if arguments.kubernetes and arguments.api_url:
        parser.error("--api-url cannot be combined with --kubernetes")

    try:
        if arguments.kubernetes:
            with kubernetes_port_forward(
                arguments.namespace,
                arguments.service,
                arguments.port_forward_port,
            ) as api_url:
                _import_files(
                    arguments.files,
                    api_url,
                    arguments.batch_size,
                    arguments.skip_existing,
                )
        else:
            _import_files(
                arguments.files,
                arguments.api_url or DEFAULT_API_URL,
                arguments.batch_size,
                arguments.skip_existing,
            )
    except (
        OSError,
        ET.ParseError,
        RuntimeError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        print(f"Import failed: {error}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

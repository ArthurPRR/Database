import argparse
import json
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Iterator


INTEGER_ATTRIBUTES = {"Id", "UserId", "Class"}
BOOLEAN_ATTRIBUTES = {"TagBased"}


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
        default="http://127.0.0.1:8000",
        help="Database primary URL (default: http://127.0.0.1:8000)",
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

    try:
        for xml_path in arguments.files:
            imported = import_file(
                xml_path,
                arguments.api_url,
                arguments.batch_size,
                skip_existing=arguments.skip_existing,
            )
            print(f"{xml_path}: processed {imported} row(s)")
    except (OSError, ET.ParseError, RuntimeError, ValueError) as error:
        print(f"Import failed: {error}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

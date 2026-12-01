import json
import os
import secrets
import threading
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException, Response

try:
    from .database import Database
except ImportError:
    from database import Database


class ReplicationUnavailable(Exception):
    pass


def _replicate_to_replicas(
    replica_urls: list[str],
    replication_token: str,
    operation: dict[str, Any],
) -> None:
    failures = []
    body = json.dumps(operation, ensure_ascii=False).encode("utf-8")
    timeout_seconds = float(
        os.environ.get("REPLICATION_TIMEOUT_SECONDS", "120")
    )
    if timeout_seconds <= 0:
        raise ValueError("REPLICATION_TIMEOUT_SECONDS must be positive")

    for replica_url in replica_urls:
        request = Request(
            f"{replica_url}/internal/replicate",
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Replication-Token": replication_token,
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout_seconds) as response:
                if not 200 <= response.status < 300:
                    failures.append(f"{replica_url}: HTTP {response.status}")
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            failures.append(f"{replica_url}: {error}")

    if failures:
        raise ReplicationUnavailable("; ".join(failures))


def _parse_document_id(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def create_app(
    database_path: str | None = None,
    replica_urls: list[str] | None = None,
    role: str | None = None,
    replication_token: str | None = None,
    partition_field: str | None = None,
    partition_count: int | None = None,
) -> FastAPI:
    app = FastAPI(title="JSONL Database API", version="1.0.0")
    database: Database | None = None
    database_lock = threading.RLock()
    node_role = role or os.environ.get("DB_ROLE", "primary")
    if node_role not in {"primary", "replica"}:
        raise ValueError("DB_ROLE must be 'primary' or 'replica'")

    if replica_urls is None:
        replica_urls = [
            url.strip().rstrip("/")
            for url in os.environ.get("REPLICA_URLS", "").split(",")
            if url.strip()
        ]
    else:
        replica_urls = [url.rstrip("/") for url in replica_urls]

    node_replication_token = (
        replication_token
        if replication_token is not None
        else os.environ.get("REPLICATION_TOKEN", "")
    )
    configured_partition_field = (
        partition_field
        if partition_field is not None
        else os.environ.get("DB_PARTITION_FIELD", "").strip()
    )
    configured_partition_count = (
        partition_count
        if partition_count is not None
        else int(os.environ.get("DB_PARTITION_COUNT", "4"))
    )

    def get_database() -> Database:
        nonlocal database
        with database_lock:
            if database is None:
                filename = database_path or os.environ.get(
                    "DB_FILE", "data/users.jsonl"
                )
                database = Database(filename)
                if configured_partition_field:
                    if (
                        database.partition_field
                        != configured_partition_field
                        or getattr(database, "partition_count", None)
                        != configured_partition_count
                    ):
                        database.enable_partitioning(
                            configured_partition_field,
                            partition_count=configured_partition_count,
                        )
                    if "id" not in database.indexes:
                        database.create_index("id")
            return database

    def require_primary() -> None:
        if node_role != "primary":
            raise HTTPException(
                status_code=403,
                detail="Writes must be sent to the primary instance",
            )

    def replicate(operation: dict[str, Any]) -> None:
        if not replica_urls:
            return
        if not node_replication_token:
            raise HTTPException(
                status_code=503,
                detail="Replication is configured without a replication token",
            )
        try:
            _replicate_to_replicas(
                replica_urls,
                node_replication_token,
                operation,
            )
        except ReplicationUnavailable as error:
            raise HTTPException(
                status_code=503,
                detail=(
                    "The local write may have been applied, but replication "
                    f"failed: {error}"
                ),
            ) from error

    @app.get("/health")
    def health(db: Database = Depends(get_database)):
        return {
            "status": "ok",
            "role": node_role,
            "replica_count": len(replica_urls),
            "partition_field": db.partition_field,
            "partition_count": getattr(db, "partition_count", None),
        }

    @app.post("/documents", status_code=201)
    def create_document(
        document: dict[str, Any],
        response: Response,
        db: Database = Depends(get_database),
    ):
        require_primary()
        if "id" not in document:
            raise HTTPException(
                status_code=400,
                detail="Document must have an id",
            )

        with database_lock:
            try:
                db.create(document)
            except ValueError as error:
                status_code = (
                    409
                    if str(error) == "Document already exists"
                    else 400
                )
                raise HTTPException(
                    status_code=status_code,
                    detail=str(error),
                ) from error

            replicate({"operation": "put", "document": document})

        encoded_id = quote(
            json.dumps(
                document["id"],
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            safe="",
        )
        response.headers["Location"] = f"/documents/{encoded_id}"
        return document

    @app.post("/documents/batch", status_code=201)
    def create_documents(
        documents: list[dict[str, Any]],
        skip_existing: bool = False,
        db: Database = Depends(get_database),
    ):
        require_primary()
        if not documents:
            raise HTTPException(
                status_code=400,
                detail="At least one document is required",
            )
        if len(documents) > 10_000:
            raise HTTPException(
                status_code=413,
                detail="A batch cannot contain more than 10000 documents",
            )

        with database_lock:
            try:
                created = db.create_many(
                    documents,
                    skip_existing=skip_existing,
                )
            except ValueError as error:
                status_code = (
                    409
                    if str(error)
                    in {
                        "Document already exists",
                        "Duplicate document id in batch",
                    }
                    else 400
                )
                raise HTTPException(
                    status_code=status_code,
                    detail=str(error),
                ) from error

            replicate(
                {"operation": "batch", "documents": documents}
            )

        return {
            "created": created,
            "skipped": len(documents) - created,
        }

    @app.get("/documents/{document_id}")
    def read_document(
        document_id: str,
        db: Database = Depends(get_database),
    ):
        value = _parse_document_id(document_id)
        with database_lock:
            document = db.read(value)
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found")
        return document

    @app.patch("/documents/{document_id}")
    def update_document(
        document_id: str,
        updates: dict[str, Any],
        db: Database = Depends(get_database),
    ):
        require_primary()
        value = _parse_document_id(document_id)
        with database_lock:
            try:
                updated = db.update(value, updates)
            except ValueError as error:
                raise HTTPException(
                    status_code=400,
                    detail=str(error),
                ) from error
            if not updated:
                raise HTTPException(
                    status_code=404,
                    detail="Document not found",
                )
            updated_document = db.read(value)
            replicate(
                {"operation": "put", "document": updated_document}
            )
            return updated_document

    @app.delete("/documents/{document_id}", status_code=204)
    def delete_document(
        document_id: str,
        db: Database = Depends(get_database),
    ):
        require_primary()
        value = _parse_document_id(document_id)
        with database_lock:
            if not db.delete(value):
                raise HTTPException(
                    status_code=404,
                    detail="Document not found",
                )
            replicate({"operation": "delete", "id": value})
        return Response(status_code=204)

    @app.post("/internal/replicate", include_in_schema=False)
    def apply_replication(
        operation: dict[str, Any],
        db: Database = Depends(get_database),
        replication_header: str | None = Header(
            default=None,
            alias="X-Replication-Token",
        ),
    ):
        if not node_replication_token:
            raise HTTPException(
                status_code=503,
                detail="Replication token is not configured",
            )
        if replication_header is None or not secrets.compare_digest(
            replication_header,
            node_replication_token,
        ):
            raise HTTPException(status_code=401, detail="Invalid replication token")

        operation_type = operation.get("operation")
        with database_lock:
            if operation_type == "put":
                document = operation.get("document")
                if not isinstance(document, dict) or "id" not in document:
                    raise HTTPException(
                        status_code=400,
                        detail="Replicated document must be an object with an id",
                    )

                existing = db.read(document["id"])
                if existing is None:
                    try:
                        db.create(document)
                    except ValueError as error:
                        raise HTTPException(
                            status_code=409,
                            detail=str(error),
                        ) from error
                elif existing != document:
                    updates = {
                        field: value
                        for field, value in document.items()
                        if existing.get(field) != value
                    }
                    try:
                        db.update(document["id"], updates)
                    except ValueError as error:
                        raise HTTPException(
                            status_code=400,
                            detail=str(error),
                        ) from error
            elif operation_type == "batch":
                documents = operation.get("documents")
                if not isinstance(documents, list) or not documents:
                    raise HTTPException(
                        status_code=400,
                        detail="Batch replication requires documents",
                    )

                seen_ids = set()
                for document in documents:
                    if not isinstance(document, dict) or "id" not in document:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                "Every replicated document must be an "
                                "object with an id"
                            ),
                        )
                    id_key = json.dumps(
                        document["id"],
                        sort_keys=True,
                        ensure_ascii=False,
                    )
                    if id_key in seen_ids:
                        raise HTTPException(
                            status_code=400,
                            detail="Duplicate document id in replicated batch",
                        )
                    seen_ids.add(id_key)

                try:
                    db.create_many(documents, skip_existing=True)
                except ValueError as error:
                    raise HTTPException(
                        status_code=409,
                        detail=str(error),
                    ) from error
            elif operation_type == "delete":
                if "id" not in operation:
                    raise HTTPException(
                        status_code=400,
                        detail="Delete operation must include an id",
                    )
                db.delete(operation["id"])
            else:
                raise HTTPException(
                    status_code=400,
                    detail="Unsupported replication operation",
                )

        return {"status": "replicated"}

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("API_HOST", "0.0.0.0"),
        port=int(os.environ.get("API_PORT", "8000")),
        workers=1,
    )

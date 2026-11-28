import json
import os
import threading
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Response

try:
    from .database import Database
except ImportError:
    from database import Database


def _parse_document_id(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def create_app(database_path: str | None = None) -> FastAPI:
    app = FastAPI(title="JSONL Database API", version="1.0.0")
    database: Database | None = None
    database_lock = threading.RLock()

    def get_database() -> Database:
        nonlocal database
        with database_lock:
            if database is None:
                filename = database_path or os.environ.get(
                    "DB_FILE", "data/users.jsonl"
                )
                database = Database(filename)
            return database

    @app.get("/health")
    def health(db: Database = Depends(get_database)):
        return {"status": "ok"}

    @app.post("/documents", status_code=201)
    def create_document(
        document: dict[str, Any],
        response: Response,
        db: Database = Depends(get_database),
    ):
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
            return db.read(value)

    @app.delete("/documents/{document_id}", status_code=204)
    def delete_document(
        document_id: str,
        db: Database = Depends(get_database),
    ):
        value = _parse_document_id(document_id)
        with database_lock:
            if not db.delete(value):
                raise HTTPException(
                    status_code=404,
                    detail="Document not found",
                )
        return Response(status_code=204)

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

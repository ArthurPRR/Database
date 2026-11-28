# JSONL Database

## REST API

Install the runtime and test dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Start the API from the repository root:

```bash
DB_FILE=data/users.jsonl python3 src/main.py
```

The service listens on `0.0.0.0:8000` by default. Configure `DB_FILE`, `API_HOST`,
and `API_PORT` with environment variables. `DB_FILE` should point into a mounted
volume when running in a container so the database, metadata, partitions, and
indexes persist together.

Interactive API documentation is available at `http://localhost:8000/docs`.

## Docker

Build the image and start the API with a named volume for persistent database
files:

```bash
docker compose up --build -d
```

Open `http://localhost:8000/docs` to use the API. The named volume
`database-data` stores the JSONL database, partitions, metadata, and indexes.
Stopping and restarting the service preserves this volume:

```bash
docker compose down
docker compose up -d
```

Do not use `docker compose down --volumes` if you want to keep the data; that
command deletes the named volume.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Check that the API and database are available |
| `POST` | `/documents` | Create a document |
| `GET` | `/documents/{id}` | Read a document |
| `PATCH` | `/documents/{id}` | Update document fields |
| `DELETE` | `/documents/{id}` | Delete a document |

Example:

```bash
curl -X POST http://localhost:8000/documents \
  -H 'Content-Type: application/json' \
  -d '{"id":1,"name":"Alice"}'
curl http://localhost:8000/documents/1
```

The `Location` header returned by `POST` is the canonical URL for the document.
IDs are encoded as JSON in that URL, preserving their JSON type (for example,
numeric ID `1` and string ID `"1"` remain distinct).

Run the test suite with:

```bash
python3 -m unittest discover -s tests -v
```

This file-backed database is intended to be accessed through one API process
per data directory. The API serializes requests within that process; multiple
processes writing to the same files are not supported.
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

## Docker replication

Compose starts one writable primary and two read-only replicas. Each instance
has its own named volume. The primary waits for both replicas to acknowledge
each create, update, and delete before returning success. If a replica is
unavailable, the API returns `503`; the write may already exist on the primary,
so check its state before retrying.

Start the cluster:

```bash
docker compose up --build -d
docker compose ps
```

Use the primary at `http://localhost:8000/docs`. Read replicas are available at
`http://localhost:8001/docs` and `http://localhost:8002/docs`; direct writes to
them are rejected.

To verify that a write is copied to every instance, create a document on the
primary, then read the same ID from all three ports:

```bash
curl -i -X POST http://localhost:8000/documents \
  -H 'Content-Type: application/json' \
  -d '{"id":42,"name":"Replica test"}'
curl http://localhost:8000/documents/42
curl http://localhost:8001/documents/42
curl http://localhost:8002/documents/42
```

You should receive `201` from the create and the same document from each read.
Also try `PATCH` and `DELETE` on port `8000`, then verify the updated or missing
document on ports `8001` and `8002`.

To verify persistence when an instance stops, first create a document while all
three instances are healthy. Then stop and restart one replica:

```bash
docker compose stop replica1
curl http://localhost:8000/documents/42
curl http://localhost:8002/documents/42
docker compose start replica1
```

After it becomes healthy again, verify the record is still available there:

```bash
curl http://localhost:8001/health
curl http://localhost:8001/documents/42
```

Each named volume (`primary-data`, `replica1-data`, `replica2-data`) preserves
that instance's files across container restarts. `docker compose down` keeps
these volumes; **do not** use `docker compose down --volumes` if you want to
keep the data.

The replication endpoint is internal to the Compose network and uses the
`REPLICATION_TOKEN` environment variable (a local-development default is
provided). This is synchronous primary-to-replica replication, not automatic
leader election: if the primary stops, a replica must be manually promoted
before writes can resume. A failed/ambiguous replication request may leave a
write on only some nodes; this prototype reports the failure but does not
provide consensus, automatic conflict resolution, or repair of divergent data.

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
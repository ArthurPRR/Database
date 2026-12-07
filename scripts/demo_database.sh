#!/usr/bin/env bash
set -Eeuo pipefail

API_URL="${API_URL:-http://localhost:8000}"
API_URL="${API_URL%/}"
DEMO_ID="demo-soutenance-user"
DEMO_DOCUMENT='{"id":"demo-soutenance-user","name":"Alice","source":"demo-soutenance"}'
UPDATED_DOCUMENT='{"id":"demo-soutenance-user","name":"Alicia","source":"demo-soutenance"}'
CURL_MAX_TIME="${CURL_MAX_TIME:-130}"
RESPONSE_FILE="$(mktemp)"
trap 'rm -f "$RESPONSE_FILE"' EXIT

usage() {
    cat <<EOF
Usage: $0 [demo|clean]

  demo  Vérifie /health puis exécute create, read, update et delete.
  clean Supprime uniquement le document réservé à cette démonstration.

API_URL peut remplacer l'URL de l'API (défaut : $API_URL).
EOF
}

request() {
    local method="$1"
    local path="$2"
    local expected_statuses="$3"
    local body="${4:-}"
    local status

    if [[ -n "$body" ]]; then
        if ! status="$(curl --silent --show-error \
            --connect-timeout 5 --max-time "$CURL_MAX_TIME" \
            --output "$RESPONSE_FILE" --write-out '%{http_code}' \
            --request "$method" "$API_URL$path" \
            --header 'Content-Type: application/json' \
            --data "$body")"; then
            echo "Échec de la requête $method $API_URL$path" >&2
            return 1
        fi
    else
        if ! status="$(curl --silent --show-error \
            --connect-timeout 5 --max-time "$CURL_MAX_TIME" \
            --output "$RESPONSE_FILE" --write-out '%{http_code}' \
            --request "$method" "$API_URL$path")"; then
            echo "Échec de la requête $method $API_URL$path" >&2
            return 1
        fi
    fi

    printf '%s %s -> HTTP %s\n' "$method" "$path" "$status"
    if [[ -s "$RESPONSE_FILE" ]]; then
        cat "$RESPONSE_FILE"
        printf '\n'
    fi

    case " $expected_statuses " in
        *" $status "*) ;;
        *)
            echo "Statut attendu : $expected_statuses ; reçu : $status" >&2
            return 1
            ;;
    esac
}

assert_json_equals() {
    python3 - "$RESPONSE_FILE" "$1" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as response_file:
    actual = json.load(response_file)
expected = json.loads(sys.argv[2])
if actual != expected:
    raise SystemExit(f"Réponse inattendue : {actual!r} (attendu : {expected!r})")
PY
}

clean_demo_record() {
    request DELETE "/documents/$DEMO_ID" "204 404"
    echo "Document de démonstration absent ou supprimé."
}

run_demo() {
    request GET "/health" "200"
    python3 - "$RESPONSE_FILE" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as response_file:
    health = json.load(response_file)
if health.get("status") != "ok" or health.get("role") != "primary":
    raise SystemExit(f"API non prête ou non primaire : {health!r}")
print(f"API prête : {health}")
PY

    clean_demo_record

    request POST "/documents" "201" "$DEMO_DOCUMENT"
    assert_json_equals "$DEMO_DOCUMENT"

    request GET "/documents/$DEMO_ID" "200"
    assert_json_equals "$DEMO_DOCUMENT"

    request PATCH "/documents/$DEMO_ID" "200" '{"name":"Alicia"}'
    assert_json_equals "$UPDATED_DOCUMENT"

    request GET "/documents/$DEMO_ID" "200"
    assert_json_equals "$UPDATED_DOCUMENT"

    request DELETE "/documents/$DEMO_ID" "204"
    request GET "/documents/$DEMO_ID" "404"
    echo "Démonstration réussie : santé, CRUD et suppression vérifiés."
}

command="${1:-demo}"
case "$command" in
    demo)
        run_demo
        ;;
    clean)
        clean_demo_record
        ;;
    -h|--help|help)
        usage
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac

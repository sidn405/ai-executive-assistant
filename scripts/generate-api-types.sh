#!/bin/sh
# Regenerates the frontend's API types from the backend's OpenAPI schema.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
schema=$(mktemp)
trap 'rm -f "$schema"' EXIT
cd "$root/backend"
uv run python -c 'import json; from app.config import Settings; from app.main import create_app
print(json.dumps(create_app(Settings(_env_file=None, app_env="test")).openapi()))' > "$schema"
cd "$root/frontend"
npx openapi-typescript "$schema" -o src/types/api.ts

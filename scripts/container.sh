#!/usr/bin/env bash
set -euo pipefail
service=${1:?Pass catalog, inventory or delivery}
image="partsflow-$service:ci"
docker build --build-arg SERVICE="$service" -t "$image" .
id=$(docker run -d -p 127.0.0.1::8000 "$image")
trap 'docker logs "$id"; docker rm -f "$id"' EXIT
address=$(docker port "$id" 8000/tcp)
curl -fsS --retry 10 --retry-delay 1 --retry-all-errors "http://$address/health" |
  python -c 'import json, sys; sys.exit(json.load(sys.stdin)["service"] != sys.argv[1])' "$service-service"

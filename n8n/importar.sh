#!/usr/bin/env bash
# Importa o agendador no n8n local (container do projeto agente-whatsapp), já com o API_TOKEN do .env.
# Uso: ./n8n/importar.sh [nome-do-container-n8n]
set -euo pipefail
cd "$(dirname "$0")/.."
CONTAINER="${1:-agente-whatsapp-n8n-1}"
TOKEN="$(grep '^API_TOKEN=' .env | cut -d= -f2-)"
[ -n "$TOKEN" ] || { echo "API_TOKEN vazio no .env"; exit 1; }
TMP="$(mktemp)"
sed "s/COLE_AQUI_O_API_TOKEN/${TOKEN}/" n8n/workflow-agendador.json > "$TMP"
chmod 644 "$TMP"
docker cp "$TMP" "$CONTAINER:/tmp/insta-agendador.json"
docker exec "$CONTAINER" n8n import:workflow --input=/tmp/insta-agendador.json
docker exec -u root "$CONTAINER" rm -f /tmp/insta-agendador.json
rm -f "$TMP"
echo "Importado (desativado). Ative em http://localhost:5678 quando quiser que rode sozinho."

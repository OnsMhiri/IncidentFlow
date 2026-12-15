#!/bin/sh
# Loads this folder into n8n. Run by the n8n-import service at every
# `docker compose up`, before n8n itself starts.
set -e
cd /workflows

import_credentials() { n8n import:credentials --separate --input=/workflows/credentials; }

# On a brand-new volume n8n has no encryption key in its database yet, and
# importing a credential fails. Starting the server once creates the key.
if ! import_credentials; then
  echo "First start: letting n8n create its encryption key, then importing again."
  n8n start &
  pid=$!
  until wget -q -O /dev/null http://localhost:5678/healthz 2>/dev/null; do sleep 2; done
  kill "$pid"
  wait "$pid" || true
  import_credentials
fi

n8n import:workflow --input=/workflows/incident_flow.json
n8n publish:workflow --id=IncidentFlowMain

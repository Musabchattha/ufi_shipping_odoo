#!/usr/bin/env bash
# Sets up and starts the UFI accounting dashboard in its own Docker container.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  cp .env.example .env
  secret=$(head -c 48 /dev/urandom | base64 | tr -d '/+=\n' | head -c 48)
  pass=$(head -c 18 /dev/urandom | base64 | tr -d '/+=\n' | head -c 14)
  sed -i "s|^APP_SECRET=.*|APP_SECRET=$secret|; s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=$pass|" .env
  chmod 600 .env
  echo "Created .env. Sign-in name: musab   password: $pass"
fi
mkdir -p data && chmod 700 data
# the container runs as user 1000
chown 1000:1000 data 2>/dev/null || sudo chown 1000:1000 data || true
docker compose up -d --build
echo "Dashboard running on port $(grep ^PORT= .env | cut -d= -f2 || echo 8090)."

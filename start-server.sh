#!/bin/sh
# Starts the backend in its container (the Docker image's start command).
#   RUN_MIGRATIONS   1 (default) = bring the database up to date first. With more than one container, set it to 0
#                    and run "python manage.py migrate" once as a one-off task before each release instead.
#   GUNICORN_WORKERS default 3 (about 2 × CPU + 1)
#   PORT             default 8000
set -e
cd "$(dirname "$0")"

if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  echo "Updating the database..."
  python manage.py migrate --noinput
fi

echo "Starting Gunicorn on port ${PORT:-8000}..."
exec gunicorn config.wsgi:application \
  --bind "0.0.0.0:${PORT:-8000}" \
  --workers "${GUNICORN_WORKERS:-3}" \
  --timeout 120 \
  --forwarded-allow-ips "*" \
  --access-logfile - \
  --error-logfile -

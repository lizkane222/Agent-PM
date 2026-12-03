#!/bin/bash
# Runs AFTER predeploy wrote the secrets. SINGLE INSTANCE ONLY: with more instances this
# would race, so add a leader check before scaling out.
set -euo pipefail
# Hardcoded on purpose: EB does not reliably carry plain env properties into hook processes.
export DJANGO_SETTINGS_MODULE=core.settings
set -a; source /opt/elasticbeanstalk/deployment/custom_env_vars; set +a
source /var/app/venv/*/bin/activate
cd /var/app/current

MEDIA="${DJANGO_MEDIA_ROOT:-/var/app/media}"
mkdir -p "$MEDIA" && chown -R webapp:webapp "$MEDIA" || echo "WARN: could not prepare $MEDIA" >&2

# Authoritative proof of which settings are live ("it did not crash" proves nothing).
python manage.py shell -c "from django.conf import settings as s; print('ACTIVE SETTINGS', s.SETTINGS_MODULE, 'DEBUG', s.DEBUG, 'DB_HOST', s.DATABASES['default'].get('HOST'))"
python manage.py migrate --noinput

#!/bin/bash
# Fetch every SecureString under $SSM_PATH into OUR OWN file (not EB's deployment/env, which
# EB regenerates between predeploy and postdeploy). The Procfile and postdeploy source it.
# Values are shell-quoted, so a quote, $ or backtick in a secret never runs as a command.
# Never prints a value. A failed fetch is logged with the AWS error and stops the deploy,
# because a silent "fetched nothing" boots the app with the wrong database.
set -uo pipefail
SSM_PATH="${SSM_PATH:-/agentpm/prod/}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(curl -s -m 2 http://169.254.169.254/latest/meta-data/placement/region || true)}}"
REGION="${REGION:-us-east-1}"
ENV_FILE=/opt/elasticbeanstalk/deployment/custom_env_vars
ERR=$(mktemp)

: > "$ENV_FILE"          # truncate: nothing else clears this file between deploys
chmod 600 "$ENV_FILE"

if ! JSON=$(aws ssm get-parameters-by-path --path "$SSM_PATH" --recursive --with-decryption \
      --region "$REGION" --output json 2>"$ERR"); then
  echo "ERROR: could not read $SSM_PATH in $REGION: $(cat "$ERR")" >&2
  exit 1
fi

printf '%s' "$JSON" | python3 -c '
import json, re, shlex, sys
names = []
for p in json.load(sys.stdin).get("Parameters", []):
    name = p["Name"].rsplit("/", 1)[-1]
    if re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
        print("export %s=%s" % (name, shlex.quote(p["Value"])))
        names.append(name)
    else:
        sys.stderr.write("WARN: skipping parameter with unusable name %r\n" % name)
sys.stderr.write("fetched %d parameters: %s\n" % (len(names), ", ".join(sorted(names))))
' >> "$ENV_FILE"

# Required for the app to boot safely; fail the deploy with a clear reason rather than start it.
for required in DJANGO_SECRET_KEY FIELD_ENCRYPTION_KEY DATABASE_URL REDIS_URL; do
  if ! grep -q "^export ${required}=" "$ENV_FILE"; then
    echo "ERROR: required secret ${required} is missing under ${SSM_PATH}" >&2
    exit 1
  fi
done

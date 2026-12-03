# Deploying AgentPM to AWS (Elastic Beanstalk + RDS + ElastiCache + CodePipeline + SSM)

App-specific steps. `aws_hosting.md` is the general playbook and explains *why* each step is
shaped this way (its "learned the hard way" notes are already applied to the files in
`deploy/aws/eb/` and `buildspec.yml`). Step numbers below refer to that playbook.

## What gets deployed

One Elastic Beanstalk **single-instance** environment (Python 3.12 / Amazon Linux 2023) runs three
processes from the `Procfile`: `web` (Daphne, HTTP + WebSockets), `worker` (Celery) and `beat`
(Celery scheduler, **exactly one**). nginx proxies `/` to Daphne with WebSocket upgrade, 30 MB
uploads and no response buffering (the agent streams tokens). The React build is bundled into the
Django app and served by WhiteNoise. Data: RDS Postgres. Broker, results and WebSocket channel
layer: ElastiCache Redis.

Repo files that drive this: `buildspec.yml`, `deploy/aws/eb/Procfile`,
`deploy/aws/eb/.ebextensions/01_options.config`, `deploy/aws/eb/.platform/hooks/predeploy/01_fetch_secrets.sh`,
`.../postdeploy/01_migrate.sh`, `.../nginx/conf.d/*`. The build copies them into the artifact.

## Step 1 decisions (ask before building)

| Question | Recommendation |
|---|---|
| Secrets | SSM Parameter Store, `/agentpm/prod/<NAME>` (SecureString) |
| HTTPS | **CloudFront in front of EB** (free, real HTTPS, no domain). Required for Google sign-in (https redirect URI), Twilio webhooks (https/wss) and Secure cookies. A custom domain + ALB is the alternative (adds an hourly ALB charge; then set the "domain + ALB" column below). |
| Instances | Single instance. Two things pin this: beat must run once, and the migrate hook assumes one instance. Move uploads to S3 before a second instance. |
| GitHub | Repo `lizkane222/Agent-PM`. Create the CodePipeline GitHub App connection as someone who can see the repo (Step 6 org-permission gotcha). |

## Step 2: RDS (Postgres)

Standard create, Dev/Test template, single-AZ, `db.t4g.micro`, gp3 20 GiB, not public, self-managed
password, initial DB name `agentpm`. Check `rds.force_ssl`: if on (or to be safe) append
`?sslmode=require` to `DATABASE_URL`. The app now percent-decodes the credentials and turns query
parameters into connection options, so a password with `@ : / ? #` must be percent-encoded:
`postgres://agentpm:p%40ss%2Fword@HOST:5432/agentpm?sslmode=require`.

## Step 2b: ElastiCache Redis (not in the playbook; this app needs it)

Celery, the Celery result store and the WebSocket channel layer (live feed, voice, chat) all use one
`REDIS_URL`. In production the app **refuses to start** unless it is `rediss://` with a password.
- Create a Redis OSS / Valkey cache, smallest node (`cache.t4g.micro`), same VPC and subnet group as
  the EB instance, **in-transit encryption on**, **AUTH token** set (16-128 chars, no `@ / "`).
- Security group: allow inbound 6379 from the EB instance's security group only (same
  "check the instance's *current* group id" rule as Step 5).
- `REDIS_URL=rediss://:AUTHTOKEN@PRIMARY-ENDPOINT:6379/0` (percent-encode the token if it has
  URL-special characters).
- `REDIS_ALLOW_INSECURE=True` exists as an explicit, logged opt-out for a trial run; do not leave it set.

## Step 3: secrets (SSM SecureString under `/agentpm/prod/`)

Required (the predeploy hook **fails the deploy** if any is missing):
`DJANGO_SECRET_KEY` (32+ random chars), `FIELD_ENCRYPTION_KEY` (a Fernet key: `python -c
"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`), `DATABASE_URL`, `REDIS_URL`.

Needed for the features you use (skipping one quietly disables that feature): `TWILIO_ACCOUNT_SID`,
`TWILIO_AUTH_TOKEN`, `TWILIO_API_KEY`, `TWILIO_API_SECRET`, `TWILIO_TWIML_APP_SID`,
`TWILIO_PHONE_NUMBER`, `VOICE_RELAY_TOKEN`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` (plus the plain properties `GOOGLE_LOGIN_ENABLED` and
`GOOGLE_LOGIN_ALLOWED_DOMAIN`; `TWILIO_SYNC_SERVICE_SID` is no longer used),
`SLACK_*`, `SALESFORCE_*`, `AIRTABLE_*`, `OKTA_*`, `ANTHROPIC_API_KEY` or the gateway settings
(see `app/.env.example` for the exact names). Hosts, URLs and flags are **not** secrets: set those as
plain EB environment properties.

Do not copy the local `app/.env` into SSM wholesale: it contains dev values (`DJANGO_DEBUG`, localhost
redirect URIs). `GOOGLE_GUEST_NOTIFICATIONS` stays **unset** (off) until you decide otherwise.

## Step 4: Elastic Beanstalk

Platform Python 3.12 on AL2023, sample application first, **Single instance**, same VPC as RDS in a
public subnet. The health check path `/health/` and `DJANGO_SETTINGS_MODULE`, `DJANGO_DEBUG=False`,
media path and `SSM_PATH` are already set by `.ebextensions`. The `Procfile` hardcodes the settings
module and sources the secrets file itself (playbook Step 7: do not trust EB's env injection).

Set these as EB environment properties (Configuration -> Software). Pick the column that matches Step 1:

| Property | CloudFront (recommended) | Domain + ALB | Plain HTTP (trial only) |
|---|---|---|---|
| `DJANGO_ALLOWED_HOSTS` | `dXXXX.cloudfront.net,<eb-env>.elasticbeanstalk.com` + the instance IP if the health check gets a 400 | your domain | EB URL |
| `PUBLIC_BASE_URL` | `https://dXXXX.cloudfront.net` | `https://app.example.com` | `http://<eb-env>.elasticbeanstalk.com` |
| `CSRF_TRUSTED_ORIGINS` | `https://dXXXX.cloudfront.net` | `https://app.example.com` | `http://<eb-env>...` |
| `CORS_ALLOWED_ORIGINS` | same as `PUBLIC_BASE_URL` | same | same |
| `DJANGO_SECURE_SSL_REDIRECT` | `False` (CloudFront already redirects; the app cannot see https, so True loops) | `True` | `False` |
| `DJANGO_COOKIE_SECURE` | `True` | `True` | `False` |
| `DJANGO_SECURE_HSTS_SECONDS` | `0` | `31536000` | `0` |
| `DRF_NUM_PROXIES` | `2` (CloudFront + nginx) | `2` (ALB + nginx) | `1` |
| `DJANGO_USE_X_FORWARDED_HOST` | `False` (CloudFront forwards the real Host) | `True` | `False` |

`PUBLIC_BASE_URL` matters: Twilio signature checks, the voice WebSocket URL, file URLs and every OAuth
redirect URI default from it. Unset behind CloudFront, Twilio calls fail with 403 and the voice socket
points at `ws://`. Other properties worth setting: `GOOGLE_LOGIN_FRONTEND_URL` (= `PUBLIC_BASE_URL`),
`WEBHOOK_THROTTLE_RATE` (default 300/min per IP), `AUTH_PASSWORD_LOGIN_DISABLED` once Google sign-in is proven.

## Step 5: permissions

- Security groups: RDS and ElastiCache each allow the EB instance's *current* security group.
- EB EC2 role (`aws-elasticbeanstalk-ec2-role`): inline policy `ssm:GetParametersByPath` and
  `ssm:GetParameter` on `arn:aws:ssm:*:*:parameter/agentpm/prod*`, plus `kms:Decrypt` on the SSM key.
  (The hook uses *by-path*; `GetParameter` alone is not enough.)
- **CodePipeline service role**: attach `AdministratorAccess-AWSElasticBeanstalk`, or the Deploy stage
  fails with `does not have the elasticbeanstalk:CreateApplicationVersion permission`.

## Step 6: CodePipeline + CodeBuild

Custom pipeline, execution mode Superseded. Source: GitHub (via GitHub App), repo `lizkane222/Agent-PM`,
branch `master` (or the feature branch to rehearse; re-select the branch in the dropdown if it says "No
Branch found"). Build: CodeBuild standard image with Node 20 and Python 3.12, using the root `buildspec.yml`.
It installs the vendored shared package and the frontend, runs the frontend tests (a red suite blocks the
deploy), builds, runs `collectstatic`, copies the React build in *after* collectstatic, copies the EB
files in, and `chmod +x` the hooks right before packaging. Set the CodeBuild env var `RUN_BACKEND_TESTS=1`
to also run the backend suite (slow). Deploy: Elastic Beanstalk, input artifact = **Build**.

## Step 7: what the hooks do (and what to read when they fail)

1. predeploy `01_fetch_secrets.sh` writes `/opt/elasticbeanstalk/deployment/custom_env_vars` (truncated
   first, values shell-quoted, mode 600). It prints the names it fetched, never values, and fails the
   deploy with the AWS error text if the path cannot be read or a required secret is missing.
2. The app starts via the `Procfile`, which sources that file.
3. postdeploy `01_migrate.sh` sources it, prints `ACTIVE SETTINGS core.settings DEBUG False DB_HOST ...`
   (check this in the full logs), prepares the media directory and runs `migrate --noinput`.

Use Logs -> Request logs -> **Full logs**, not the inline view. Error wording for the database is in
playbook Step 7.5 (refused = wrong host, closed unexpectedly = add `sslmode=require`, timeout = security group).

## Step 9: CloudFront (only if you chose it)

Origin type **Other**, origin domain = the EB environment hostname, origin protocol HTTP only, viewer
protocol **Redirect HTTP to HTTPS**, allowed methods **all seven** (GET, HEAD, OPTIONS, PUT, POST, PATCH,
DELETE), cache policy **CachingDisabled**, origin request policy **AllViewer** (never the except-Host
variant). No CloudFront Function or custom policy (dead ends 1-3). WebSockets work through CloudFront.
After creating it, put the `*.cloudfront.net` name into `DJANGO_ALLOWED_HOSTS`, `PUBLIC_BASE_URL`,
`CSRF_TRUSTED_ORIGINS` and `CORS_ALLOWED_ORIGINS`, and redeploy.
**Timeout to watch:** CloudFront's origin response timeout is 30 s by default. A silent stretch longer than
that (a slow tool round in agent chat) returns a 504; raise it via a Service Quotas request (up to 60 s
without a quota increase beyond that), and watch for it in the first week.

## Integrations to re-point after the first green deploy

All URLs use `PUBLIC_BASE_URL` as the host:
- **Twilio**: the TwiML App's Voice URL -> `<PUBLIC_BASE_URL>/api/v1/realtime/voice/twiml/`; status callback
  `/api/v1/realtime/voice/status/`; recording callback `/api/v1/realtime/voice/recording/`. ConversationRelay
  connects to `wss://<host>/ws/voice-relay/` with `VOICE_RELAY_TOKEN` (served by Django; the Node
  `voice-relay-server` and the Twilio Functions are the dev-tunnel path and are not deployed). The old public
  `relay` Function was renamed to `relay.protected.js`, so any TwiML App still pointing at it must be changed.
  A2P/toll-free registration is still needed before SMS reminders deliver.
- **Google**: add `<PUBLIC_BASE_URL>/api/v1/auth/google/callback/` (sign-in) and
  `/api/v1/integrations/google/callback/` and `/gmail/callback/` (calendar, Gmail) to the OAuth client. Use a
  separate production client, not the local one (playbook Step 10). Existing grants keep older scopes until
  users reconnect. For near-real-time calendar push set `GOOGLE_WEBHOOK_BASE_URL=<PUBLIC_BASE_URL>`
  (this enables push; leave unset to rely on the 5-minute sync).
- **Salesforce / Slack / Okta**: update each app's callback list the same way, and set the matching
  `*_REDIRECT_URI` only if it differs from the `PUBLIC_BASE_URL` default.

## Step 8: verification checklist

- Pipeline green; EB health Green; full logs show the secrets hook, the `ACTIVE SETTINGS` line and migrate.
- `<PUBLIC_BASE_URL>/health/` returns 200; the site is the real app, not the sample page.
- Sign in, **reload the page, and confirm you stay signed in** (the refresh token is an HttpOnly cookie that
  must be Secure over HTTPS; this is the check that exposes a wrong cookie/redirect setting).
- Celery: exactly one `worker` and one `beat` (`ps aux | grep celery`); the 5-minute Google sync fires.
- Upload a file and open it; call the Twilio webhook (a signed request returns 200, unsigned 403).
- Open the activity feed in two accounts and confirm each sees only its own events.
- Browser traps: use a private window or DevTools "Disable cache" when judging a redirect fix.

## Before scaling beyond one instance

Move uploads to S3; run beat on one instance only; add a leader check to the migrate hook; add a shared
Django cache (rate limits, throttles and the Google sync lock are per process today); put the instance
behind an ALB and use the "Domain + ALB" column.

## Known limits after the security work

The access token is still in memory and sent as `?token=` on WebSockets (browsers cannot set headers there),
so scrub query strings from any proxy logs. Login and refresh responses still include the refresh token in the
JSON body for non-browser clients. Per-process caches mean per-instance rate limits.

# AWS hosting playbook (Elastic Beanstalk + RDS + CodePipeline + SSM)

This is a generalized write-up of the process used to move Segment Archistrator from
Render onto AWS. It's meant to be handed to an agent deploying a **different** app the
same way. Do not copy the specific names/values below verbatim — the first step is
always to read the target app's own code and figure out its real requirements, then
apply this methodology.

This version includes corrections from real mistakes made the first time through —
several of them cost multiple failed deploys and hours of log-diving to track down.
Where a section says "learned the hard way," that's not theoretical — it's exactly
what went wrong and why the fix looks the way it does.

## Step 0: audit the target app before touching AWS

Read the target repo before proposing anything. Specifically look for:

- An existing deploy config for whatever host it's currently on (Render's
  `render.yaml`, a `Procfile`, a `Dockerfile`, a `fly.toml`, CI workflow files, etc.).
  These almost always contain the exact build command, start command, and env var
  list you need — don't guess at them.
- The web framework's settings/config for anything that assumes the *old* host's
  behavior. The most common and most dangerous one: a previous host that always
  terminates TLS for you (Render, Heroku, Fly.io all do), reflected in code as
  hard-coded `SECURE_SSL_REDIRECT = True` / `SESSION_COOKIE_SECURE = True` /
  equivalent. AWS does **not** give you HTTPS for free on a load balancer's default
  URL — only once you own a domain and attach an ACM cert. If the target app hasn't
  decided on a domain yet (see Step 2), these need to become env-gated instead of
  hard-coded, or the app will break the moment it's reachable over plain HTTP
  (session cookies silently stop being sent, or the app redirect-loops).
- Anything that reads a host-specific env var as a fallback (e.g.
  `RENDER_EXTERNAL_HOSTNAME`). Harmless to leave as dead code on AWS, but flag it.
- What actually needs a build step beyond `pip install`/`npm install` — e.g. a
  frontend that needs compiling, `collectstatic`-equivalent static asset prep,
  anything that needs to run once per deploy (migrations, fixture loads, cache
  warming). AWS's Elastic Beanstalk Python/Node/Ruby platforms do **not** run a
  frontend build step for you, and do not run framework migration commands
  automatically.
- The full list of required env vars/secrets (an `.env.example` is usually the
  fastest way to get this), and which of them are genuinely sensitive (API keys,
  encryption keys, DB credentials) vs. plain config (hostnames, feature flags).
- **What the framework's entrypoints default to when a settings/env var is
  unset.** Check every entrypoint separately — `manage.py`, `wsgi.py`, any one-off
  script — because they can default differently from each other. In this app,
  `manage.py` defaulted to dev settings when `DJANGO_SETTINGS_MODULE` was unset,
  while `wsgi.py` defaulted to prod. That mismatch is exactly why the web process
  looked fine (prod default) while a one-off hook script silently ran under dev
  settings (manage.py's default) — see Step 7.

## Step 1: clarifying questions to ask the human, up front

Don't guess on these — getting them wrong costs real time/money to unwind:

1. **How should secrets be stored?** Options: AWS Secrets Manager (costs ~$0.40/secret/month,
   has rotation), SSM Parameter Store (free standard tier, no rotation UI), or
   something the team already uses elsewhere. Default to SSM Parameter Store if the
   human has no preference — it's free and sufficient for most small apps.
2. **Is there a custom domain available, or is this launching on the default AWS
   URL for now?** This gates almost everything about TLS:
   - A custom domain costs money to register (roughly $3–15/year depending on TLD,
     via Route 53 or elsewhere) and isn't optional/free — say this plainly before
     assuming the human wants one. Domain registration is also not something to
     register and bill without their explicit go-ahead; treat it like any other
     recurring charge.
   - No HTTPS is possible without a domain (you cannot get a public ACM cert for
     `*.elasticbeanstalk.com` or `*.amazonaws.com` — you don't own that domain).
   - **A free alternative that still gives real HTTPS with no domain purchase**:
     put CloudFront in front of the Elastic Beanstalk environment. CloudFront
     issues a trusted cert for free on its own `*.cloudfront.net` URL. The URL is
     unbranded, but if "free" matters more than "looks nice," this is the real
     third option — see Step 9, which covers this in full including a costly
     dead end to avoid.
   - If going HTTP-only with no CloudFront either (simplest, but shows a browser
     security warning to every visitor — reconsider this if the app is ever shown
     to customers/externally, not just used internally), the app needs to be
     adjusted to tolerate plain HTTP (see Step 0's TLS point) and any OAuth-style
     login provider that requires an `https://` redirect URI needs to be deferred.
3. **Does the app need more than one instance, or is Single-instance EB fine?**
   Single-instance avoids the load balancer's hourly charge and sidesteps any
   "leader-only" complexity for one-off deploy commands (migrations etc. just run
   once, trivially, since there's only one instance). Default to single-instance for
   a small/low-traffic app; revisit if real load appears. This also determines your
   CloudFront origin type in Step 9 — Single-instance EB has no load balancer, so
   CloudFront's origin type must be "Other" (custom origin by hostname), not
   "Elastic Load Balancer" (which only lists actual ALB/NLB resources).
4. **Which repo/org is this ultimately going to live in**, and does the human
   already have the access needed to wire up a GitHub connection there? (See the
   GitHub App gotchas in Step 6 — this is a frequent, non-obvious blocker, and it
   has a near-identical counterpart for GCP project creation in Step 10 if Google
   OAuth is in scope.)

## Step 2: the database (RDS)

- Engine: plain **PostgreSQL** (or MySQL if that's what the app uses) — not **Aurora**
  unless there's a specific reason to want it. Aurora is a separate, pricier,
  higher-minimum-size product that happens to speak the same wire protocol; it's
  overkill for a small app.
- Creation method: **Standard create** ("full configuration"), not **Easy create**
  ("express configuration") — Easy create hides the fields you need to control
  (public accessibility, VPC/security group, initial DB name).
- **Template**: picking "Production" vs "Dev/Test" only changes *default* values for
  fields further down the form — every field stays editable regardless. But
  "Production" defaults to notably more expensive choices (bigger instance class,
  Provisioned IOPS storage, longer backup retention, Multi-AZ in some flows) that are
  easy to miss overriding. Prefer **Dev/Test** for a small app to get cheap defaults
  out of the box, and explicitly verify the fields below either way.
- **Availability**: Single-AZ (1 instance), not Multi-AZ, unless the app genuinely
  needs failover — Multi-AZ roughly doubles/triples the instance cost.
- **Instance class**: Burstable classes, `db.t4g.micro` or `db.t3.micro`. This is the
  single biggest lever on the cost estimate — a Production-template default
  (something like `db.m5.large`) can turn a ~$15/month database into a ~$140+/month
  one. Always double check the instance class explicitly.
- **Storage type**: General Purpose SSD (gp3), not Provisioned IOPS — the other
  common source of a cost blowup.
- **Allocated storage**: the engine's minimum (20 GiB for Postgres) is almost always
  enough to start. Leave storage autoscaling on with a modest cap as a safety net.
- **Public access**: No. Lock it down to a specific security group, opened later to
  only the compute tier (Step 4) — never to the whole internet.
- **Credentials**: self-managed (you set a password, you store it), not "Managed in
  Secrets Manager," if the human already chose SSM Parameter Store in Step 1 — no
  reason to pay for Secrets Manager just for this one credential when the app itself
  needs several other secrets stored the same way regardless.
- **Initial database name**: match whatever the app's local `DATABASE_URL` already
  expects, so you don't have to create it by hand afterward.
- Skip Enhanced Monitoring, RDS Proxy, and custom KMS keys for a small app — all add
  cost/complexity with no benefit at this scale.
- **Check whether the instance enforces SSL** (some default parameter groups do,
  via `rds.force_ssl`). If so, the connection string needs `?sslmode=require`
  appended — see the connection troubleshooting table in Step 7.5.

## Step 3: secrets in SSM Parameter Store

- Convention: `/<app-name>/<env>/<SECRET_NAME>`, e.g. `/my-app/prod/SECRET_KEY`.
- Type: **SecureString** for every single one — plain `String` won't decrypt
  correctly when fetched with `--with-decryption` later.
- Only put genuinely sensitive values here (app secret key, DB connection string
  with embedded password, encryption keys, third-party API tokens/client secrets).
  Non-secret config (hostnames, feature flags, non-sensitive IDs) should be plain
  Elastic Beanstalk environment properties instead — don't SSM-ify everything
  indiscriminately.
- Watch for special characters in a generated DB connection string password (`: /
  @ ? #`) — these collide with the URL syntax of a `postgres://user:pass@host/db`
  style string and need percent-encoding, or the app's DB URL parser will misparse
  the string.
- If the app has genuinely optional integrations (a feedback form backed by a
  third-party API, an analytics catalog sync, etc.), it's fine to skip creating those
  secrets at first pass — most apps built with this pattern already treat "secret
  unset" as "feature quietly disabled," not an error. Confirm that's actually true in
  the target app's code before assuming it, though.

## Step 4: Elastic Beanstalk application + environment

- Platform/version: match whatever the app pins locally (check for a
  `.python-version`/`.nvmrc`/equivalent) — don't default to "whatever's newest."
- Start with **Sample application** as the code source — don't try to hand it real
  code before the pipeline (Step 6) exists.
- Environment type: Single instance (see Step 1, question 3) unless there's a reason
  not to.
- A **`Procfile`** at the repo root is required for Python/Ruby-style platforms —
  Elastic Beanstalk doesn't autodetect how to start a Django/Rails/etc. app the way
  it autodetects Node. Basic example: `web: gunicorn <wsgi-module>:application --bind
  0.0.0.0:8000`. **See Step 7 for why this needs to be more defensive than that** —
  the plain version trusts EB to inject environment properties correctly into this
  exact process, and that trust turned out to be misplaced at least once.
- Health check path: set explicitly to whatever the app's real health endpoint is —
  the default `/` is wrong for many apps and causes false "unhealthy" states even
  when the app is fine.
- Network: same VPC as the RDS instance from Step 2; a public subnet (the instance
  needs outbound internet access for its own dependency install step during
  deploys).
- Non-secret environment properties go here directly (Configuration → Software):
  the app's settings-module selector, `ALLOWED_HOSTS` (set this *after* the
  environment exists and you know its URL — and again after Step 9 if a CloudFront
  domain gets added later).

## Step 5: wiring compute to database, and permissions

- **Security group**: the EB instance needs an inbound allowance on the database's
  security group for its DB port. Many AWS accounts now have RDS's own guided
  **"Set up EC2 connection"** wizard (Databases → select DB → there's a prompt/button
  for this) that automates exactly this — pick the EC2 instance belonging to the new
  EB environment and let it configure the rule, rather than hand-editing security
  groups unless that wizard isn't available.
  - **Gotcha, learned the hard way**: the wizard can create a *brand-new* security
    group (e.g. named `rds-ec2-1`) rather than adding a rule to the one you already
    created, and attach both to the database. If connectivity ever regresses after
    working once (symptom: `connection timeout expired`, not `connection refused` —
    see Step 7.5), the EB instance's *actual current* security group ID may no
    longer match whatever the wizard captured. Verify directly: EC2 → Instances →
    the instance → **Security** tab → compare its security group ID against what's
    allowed in the database's inbound rules. When in doubt, add a fresh explicit
    rule yourself (RDS → database → the security group → Inbound rules → Edit →
    Add rule → type matching the DB engine, source = the EC2 instance's actual
    current security group ID) rather than trusting a rule from an earlier wizard
    run.
- **IAM — two separate roles need permissions, not just one**:
  - The EB EC2 instance role (AWS creates `aws-elasticbeanstalk-ec2-role`
    automatically) needs an inline policy granting `ssm:GetParameter` scoped to
    `arn:aws:ssm:*:*:parameter/<app-name>/<env>/*`, plus `kms:Decrypt` on
    `arn:aws:kms:*:*:alias/aws/ssm` (assuming the default SSM-managed key) —
    without this, the predeploy secrets hook (Step 7) will silently fetch nothing.
  - **The CodePipeline service role (separate from the above, learned the hard
    way)** needs Elastic Beanstalk permissions too, or the Deploy stage fails with
    `The provided role does not have the elasticbeanstalk:CreateApplicationVersion
    permission` — even though you picked Elastic Beanstalk as the deploy target
    when creating the pipeline. Fix: IAM → Roles → find the pipeline's service role
    (Pipeline's own **Settings** tab shows its name, or search IAM for
    `AWSCodePipelineServiceRole-<region>-<pipeline-name>`) → Add permissions →
    Attach policies → attach the AWS-managed policy
    **`AdministratorAccess-AWSElasticBeanstalk`** (this is the current name for
    what used to be called `AWSElasticBeanstalkFullAccess` — AWS renamed it).

## Step 6: CodePipeline

- **Build custom pipeline**, execution mode **Superseded** (the standard choice
  unless there's a specific reason for Queued/Parallel).
- **Source**: GitHub (via GitHub App). This has several non-obvious gotchas, learned
  the hard way:
  - **Private repos work completely fine** — this source type authenticates as an
    installed GitHub App, not via public visibility. Don't make a repo public to fix
    a connection problem; that's not the actual issue.
  - A GitHub App can be **installed multiple times** — once under a personal
    account, once under an org, etc. A connection tied to the wrong installation ID
    will fail to see a repo that very much exists and that you can see fine via your
    own git/SSH credentials. If a repo you just typed in doesn't show up as an
    autocompleted suggestion (you have to use a "Use entered value" fallback
    instead), that's a strong signal the connection's installation can't actually
    see it — don't ignore that signal.
  - **Connection name has a 32-character limit.** Don't name it after the full
    `org/repo` path if that's longer than 32 chars — it's just a label, give it
    anything short.
  - **"You don't have permission to create the connection... an owner... must give
    the app read-only access to members of the organization."** — this means exactly
    what it says: this is now a GitHub org-permissions problem, not an AWS problem.
    Only an actual owner of that GitHub org can either (a) create the connection
    themselves, or (b) go into the org's installed-GitHub-Apps settings and grant
    members read access to that installation. There is no AWS-side workaround; find
    that person. This is the same category of blocker as the GCP project-creation
    permission issue in Step 10 — expect it, don't be surprised by it.
  - Once an org admin grants access to an existing shared GitHub App installation,
    its permissions may be **broader than what you specifically asked for** (e.g.
    admin/webhook write access) — this is normal for a shared installation used by
    multiple teams/repos, not something your request caused. Worth a one-line
    mention back to whoever approved it, not something to block on.
  - **"No Branch [X] found for FullRepositoryName [...]" even though the branch
    verifiably exists** (confirm with `git ls-remote --heads <remote>`) — usually
    means the connection cached "this repo has no branches" from a moment when the
    repo was empty (e.g., you picked it in the wizard before the first push landed).
    Fix: edit the pipeline's Source action, open the branch dropdown, and explicitly
    re-select the branch (even if the text already shows the right name) to force a
    fresh lookup, rather than just retrying the same execution.
  - If the repo gets **renamed** after the connection/pipeline already exist (e.g.
    `my-app` → `app`), git pushes to the old remote URL keep working via GitHub's
    automatic redirect, and the existing pipeline connection generally keeps
    working too — don't assume a rename broke something without evidence.
- **Build**: AWS CodeBuild, with a `buildspec.yml` at the repo root that mirrors
  whatever the old host's build command did — install deps, build the frontend if
  there is one, run the framework's static-asset-collection step, and (optional but
  good practice) run the frontend test suite here so a red suite blocks the deploy.
  Match the Node/Python/etc. runtime versions to what's pinned locally.
  - **Explicitly `chmod +x` any `.platform/hooks/*` scripts as a build command,
    right before CodeBuild packages the artifact** — learned the hard way.
    Zipping as a CodePipeline artifact does not reliably preserve git's executable
    bit, and Elastic Beanstalk **silently** fails to run a non-executable hook
    (symptom: a generic `Engine execution has encountered an error` /
    `Instance deployment failed` with nothing more specific in the high-level
    event log — you have to dig into the full deployment logs to even suspect
    this). Don't rely on git alone to carry the permission through; force it in
    the buildspec:
    ```yaml
    - chmod +x .platform/hooks/predeploy/*.sh .platform/hooks/postdeploy/*.sh
    ```
- **Test stage**: skip it unless there's an actual existing CI test stage to reuse.
- **Deploy**: AWS Elastic Beanstalk, targeting the application/environment from Step
  4, with the **Build** stage's artifact as input — not Source's artifact, since
  Source alone doesn't have the compiled frontend/installed deps.

## Step 7: one-off deploy commands (migrations, seed data, etc.) — ordering matters

This is the subtlest part and the one most likely to get built wrong on a first
pass. Elastic Beanstalk (Amazon Linux 2023 platforms) runs deploy hooks in this
order:

1. `.platform/hooks/prebuild`
2. `.ebextensions` `commands`/`container_commands` (and option_settings)
3. `.platform/hooks/predeploy`
4. — app is deployed/restarted —
5. `.platform/hooks/postdeploy`

**Consequence**: if secrets (DB connection string, app secret key) are fetched from
SSM in a `predeploy` hook (step 3), anything that needs those secrets — migrations,
fixture loads, cache warms — must run in `postdeploy` (step 5), **not** in
`.ebextensions` `container_commands` (step 2), because step 2 runs *before* the
secrets exist.

### The handoff file between predeploy and postdeploy is not what it looks like — learned the hard way

The obvious design is: have `predeploy` append `export NAME="value"` lines to
`/opt/elasticbeanstalk/deployment/env` (the file EB itself uses), and have
`postdeploy` `source` that same file. **This does not reliably work.** In practice,
`predeploy` can log a successful fetch and append for every secret, and
`postdeploy` can `source` that exact path moments later and get *none* of it —
the file reads back as if EB regenerated or reset it in between, even though
nothing in AWS's documentation says it will. The failure is silent: no error from
either hook, just a Django/Rails/whatever process that mysteriously falls back to
default/local config (symptom here: `psycopg.OperationalError: connection ... to
server at "127.0.0.1"` even though the real `DATABASE_URL` was confirmed fetched
seconds earlier).

**Fix**: don't use EB's own env file as the handoff. Use a file only your own hooks
touch:

- `predeploy` script writes to something like
  `/opt/elasticbeanstalk/deployment/custom_env_vars` instead — **truncate it first**
  (`: > "$ENV_FILE"`) so repeated deploys don't accumulate every previous deploy's
  lines on top of each other, since nothing else ever clears this file.
- `postdeploy` sources that same custom path, not EB's.
- **Escape each value** before writing `export NAME="value"` — a secret containing
  a `"`, `` ` ``, `$`, or `\` would otherwise either break the file for every later
  `source` of it, or get executed as a shell command:
  ```bash
  escaped=${value//\\/\\\\}
  escaped=${escaped//\"/\\\"}
  escaped=${escaped//\$/\\\$}
  escaped=${escaped//\`/\\\`}
  ```
- Skip (don't fail the deploy), but **log *why***, if a given parameter doesn't
  exist, for secrets that are genuinely optional. Don't silently swallow the AWS
  CLI error (`2>/dev/null`) — capture it and echo it to stdout/stderr instead. A
  hook that reports success while quietly fetching nothing is exactly what cost
  the most debugging time here; the fix is cheap (a few extra lines) and the
  payoff is that the *next* deploy's logs tell you the real reason (permission
  denied vs. wrong parameter path vs. region mismatch) instead of another guess:
  ```bash
  if value=$(aws ssm get-parameter --name "$name" --with-decryption \
      --region "$REGION" --query 'Parameter.Value' --output text 2>"$err_file"); then
    # ... escape and append ...
  else
    echo "WARN: could not fetch $name: $(cat "$err_file")" >&2
  fi
  ```

### The one-off script's own settings-module fallback can't be trusted either — learned the hard way

Don't assume a framework's entrypoints agree on defaults (see Step 0's note on
this). In this app, `manage.py` defaulted to dev settings when
`DJANGO_SETTINGS_MODULE` was unset, and the hook's own shell environment — even
after fixing the handoff file above — still didn't reliably carry that one
specific *plain* (non-secret) EB environment property through to a one-off hook
script's process. **Don't assume**: hardcode it directly in any hook script that
runs management commands against prod, since the script only ever runs in one
environment anyway:
```bash
export DJANGO_SETTINGS_MODULE=config.settings.prod  # or equivalent
```

**And this turned out to apply to the actual running web process too, not just
hooks.** The plain `Procfile` line
(`web: gunicorn <module>:application --bind 0.0.0.0:8000`) trusts Elastic
Beanstalk to inject the right environment into exactly that process — and that
trust was misplaced here too (symptom: the live site serving a full `DEBUG=True`
debug page, with the page's own settings dump confirming `SETTINGS_MODULE:
'<dev-settings>'` — the single most reliable way to check this, since **"the
process didn't crash" is not evidence it's running under prod settings.** Dev
settings are usually designed to tolerate missing secrets gracefully (generate a
throwaway key, etc.), so a healthy-looking boot proves nothing about which
settings module is actually active). Fix: make the `Procfile` itself defensive,
hardcoding the settings module and sourcing the secrets file directly, rather than
trusting injection:
```
web: bash -c 'export DJANGO_SETTINGS_MODULE=config.settings.prod; source /opt/elasticbeanstalk/deployment/custom_env_vars 2>/dev/null || true; exec gunicorn <module>:application --bind 0.0.0.0:8000'
```

- `postdeploy` script (full pattern): hardcode the settings module, source the
  custom secrets file, activate the app's venv
  (`/var/app/venv/*/bin/activate` on AL2023 Python platforms), `cd` to
  `/var/app/current`, then run whatever one-off commands the app needs. Note in a
  comment if this assumes single-instance (no leader election) — if the app ever
  moves to a multi-instance environment, these need a leader check or they'll race
  across instances.
- `.ebextensions` is still the right place for things that are genuinely just
  config/option_settings with no dependency on secrets — e.g. the health check path.

## Step 7.5: database connection errors — the exact wording tells you what's actually wrong

When `migrate` (or any DB connection attempt) fails during `postdeploy`, the exact
error message maps to a specific root cause — don't guess, read it carefully:

| Error wording | Means | Fix |
| --- | --- | --- |
| `connection refused` | Nothing is listening at that host:port from the app's perspective — usually means it's talking to the wrong host entirely (e.g. a stale/default `127.0.0.1` because `DATABASE_URL` never actually arrived — see the handoff-file section above) | Confirm the actual `DATABASE_URL` reached the process; fix the handoff before anything else |
| `server closed the connection unexpectedly` | It *did* reach the real database, which then actively dropped the connection — commonly means the database requires SSL and the connection string didn't request it | Append `?sslmode=require` to the connection string |
| `connection timeout expired` | Packets are going nowhere and getting no response — almost always a security group / network path problem, not an app or credentials issue | Re-verify the EB instance's *current* security group ID is actually the one allowed on the database's security group (see Step 5's wizard gotcha) |

Each of the three above was hit once, in that order, during this migration — each
one looked superficially similar ("the database still isn't working") but needed a
completely different fix. Resist the urge to re-try the same fix twice; read the
specific wording again first.

## Step 8: verification checklist

- Pipeline: Source → Build → Deploy all green.
- Elastic Beanstalk environment: Green health.
- **Pull the FULL logs, not the truncated inline view.** Elastic Beanstalk's
  Deployment Logs panel often shows only "last N of M lines" — which can cut off
  exactly the hook's output you need if something *else* also logged after it
  (e.g. the predeploy hook's own diagnostic output, cut off by a later postdeploy
  traceback). Use Logs → Request logs → **Full logs**, not the inline summary,
  when debugging anything that happened earlier in the sequence than the visible
  error.
- EB logs show the predeploy and postdeploy hook scripts running without error —
  this is the first real test of secrets-fetch + migrations against the actual
  database, not just configuration that looks right on paper.
- Visit the app's URL: confirm it's the real app, not the "Sample application" page.
- Hit the health check endpoint directly.
- **Sign in / session persistence test**: confirm a session survives a page
  reload. This is the single most likely thing to look fine in every config
  screen and still be silently broken in practice — it directly tests whether
  `SESSION_COOKIE_SECURE`/cookie handling actually matches the real scheme the
  app is being served over.
- If something looks wrong and you suspect a settings-module/environment
  mismatch, don't infer from "it didn't crash" — force something that reveals the
  actual active settings module (a debug error page, a logged value, anything
  authoritative) rather than guessing from secondary symptoms.
- Run the app's own automated test suite (`pytest`, `npm test`, etc.) locally against
  prod-like settings as an extra check before/alongside the first real pipeline
  run — faster feedback loop than waiting on a full pipeline execution each time.

## Step 9: HTTPS when the origin is a plain Elastic Beanstalk environment, without paying for a domain or a load balancer

If Step 1 landed on "CloudFront, not a custom domain," this is the part that cost
the most time to get right — mostly from AWS features that *look* like they'll
solve the problem but turn out to be dead ends. Read this whole section before
starting; it'll save repeating the same wrong turns.

### Set up the distribution

1. CloudFront → Create distribution.
2. **Origin type**: if the EB environment is Single-instance (no load balancer),
   select **"Other"** (custom origin by publicly resolvable URL) — "Elastic Load
   Balancer" only lists actual ALB/NLB resources, which don't exist here.
3. **Origin domain**: the EB environment's own hostname (no `http://` prefix).
4. **Origin protocol**: HTTP only — this leg stays inside AWS, it's fine.
5. **Viewer protocol policy**: Redirect HTTP to HTTPS.
6. **Allowed HTTP methods**: explicitly widen this to GET, HEAD, OPTIONS, PUT,
   POST, PATCH, DELETE — the default only allows GET/HEAD, which breaks any app
   making real API calls.
7. **Cache policy**: the managed `CachingDisabled` policy — this is a dynamic,
   cookie-driven app, not a static site; caching would leak one user's response to
   another or serve stale pages.
8. **Origin request policy**: the managed `AllViewer` policy (forwards cookies,
   headers, query strings unchanged, **including the real `Host` header** — see
   the dead end below for why this specific detail matters). Do **not** use
   `AllViewerExceptHostHeader` for an app that does any host-based redirect logic.
9. Consider enabling CloudFront's built-in rate-limiting (WAF rate-based rule) —
   cheap insurance for an app sitting on a `t3.micro`/`t4g.micro` that could be
   knocked over by an accidental flood or a scanner bot. It is **not actually
   free** — it provisions an AWS WAF Web ACL, roughly $5–6/month base plus a small
   per-million-requests charge. Worth it at this scale; just don't assume
   "enable security protections" is a no-cost checkbox.
10. After creating the distribution, update the app's `ALLOWED_HOSTS` (and
    anything else host-dependent) to include the new `*.cloudfront.net` domain.

### Dead end #1: `AllViewerExceptHostHeader` breaks any host-based redirect

If the app has any logic that redirects based on its own hostname (e.g. Django's
`SECURE_SSL_REDIRECT`), using an origin request policy that *substitutes* the
`Host` header with the origin's own hostname (`AllViewerExceptHostHeader`) means
the app never sees the public CloudFront domain as its host — only the EB
environment's own hostname. A host-based redirect then sends every visitor to the
one URL that can never work over HTTPS (the raw EB hostname has no TLS listener at
all), producing a loop between "redirects to the broken URL" and "that URL times
out." **Use `AllViewer` instead**, which preserves the real `Host` header.

### Dead end #2: there is no way to make an edge function add `X-Forwarded-Proto`

The natural next instinct, once an app's HTTPS-detection logic needs to see
*some* evidence of the real scheme, is to write a small CloudFront Function or
Lambda@Edge function that stamps `X-Forwarded-Proto: https` onto the request
before it reaches the origin. **This cannot work, by design, no matter which kind
of function or which event type you attach it to.** `X-Forwarded-Proto` is on
CloudFront's permanent disallowed-headers list for *every* edge function — adding
it fails CloudFront's own validation and returns an immediate `502` to every
single visitor (error text: *"The CloudFront function tried to add a disallowed
header"*). This isn't a viewer-request-specific restriction either; it's global,
covering CloudFront Functions and Lambda@Edge alike, at every event type.

Separately, even without a function involved, CloudFront **unconditionally strips
`X-Forwarded-Proto`** on every request it sends to a custom origin — there is no
origin request policy setting that preserves it either.

(Smaller, related trap along the way: CloudFront Functions only support the
*Viewer request* and *Viewer response* events — *Origin request*/*Origin
response* are Lambda@Edge-only, which also has real per-invocation cost unlike
CloudFront Functions. And a CloudFront Function has to be explicitly **Published**
— moved from "Development" to "Live" stage — before a distribution behavior can
even select it; saving the code alone isn't enough, and the association dropdown
will just look unexpectedly empty/unselectable until you do.)

### Dead end #3: the header CloudFront *does* support for this costs $200/month

AWS's actual supported mechanism is a different, CloudFront-specific header:
`CloudFront-Forwarded-Proto`. It's real, and it does what you want — but
forwarding it to a custom origin requires creating a **custom** origin request
policy, and as of AWS's newer CloudFront flat-rate pricing plans (Free / Pro /
Business / Premium), **custom origin request policies are gated behind the
Business plan specifically — $200/month** (vs. $0 for Free, $15 for Pro). That's
wildly disproportionate for a low-traffic internal app, and not worth it just to
make per-request HTTPS detection work.

### The actual fix: don't detect it per request at all

CloudFront's Viewer Protocol Policy (step 5 above, "Redirect HTTP to HTTPS")
already guarantees, structurally, that *every* request which reaches the origin
came from a real HTTPS connection to the viewer — regardless of whether the app
can prove that from a header. So:

- Turn the app's own HTTPS redirect **off** (e.g. `SECURE_SSL_REDIRECT = False`)
  — CloudFront already does this at the edge; having the app *also* try, with no
  reliable way to detect it's already secure, is exactly what produces an
  infinite redirect loop.
- Hardcode secure cookies **on** (`SESSION_COOKIE_SECURE = True`,
  `CSRF_COOKIE_SECURE = True`) rather than tying them to the same (broken)
  detection. These two settings apply to every `Set-Cookie` the app issues
  regardless of whether `request.is_secure()` can be determined — they don't need
  the header at all, so hardcoding them is both safe and the only way they
  actually take effect in this topology.
- Leave HSTS off (`SECURE_HSTS_SECONDS = 0`). Most frameworks' security
  middleware (Django included) only emits the HSTS header when it believes the
  current request is secure — which, again, can never be confirmed here — so
  setting a nonzero value is dead configuration that silently never fires.
- Skip the CloudFront Function/custom policy entirely; detach any you created
  while chasing dead ends #1–#3 above, and revert the origin request policy back
  to the plain managed `AllViewer` policy. No AWS plan upgrade needed.

### A browser-caching trap while verifying any of this

A permanent redirect (`301`, which `SECURE_SSL_REDIRECT`-style logic issues by
default) gets cached aggressively by browsers. After fixing a redirect bug
server-side, reloading normally can still show the *old* broken behavior, purely
from the browser's own cache — which looks identical to "the fix didn't work."
Verify with a method that bypasses this: a different browser entirely, or Chrome
DevTools → Network tab → check **Disable cache** → hard-reload (`Cmd+Shift+R`) with
DevTools still open. If HSTS was ever actually sent (it's a stronger, longer-lived
form of this same trap), `chrome://net-internals/#hsts` lets you delete the
cached policy for a specific domain directly.

## Step 10: Google OAuth, if the app has it

- **Client ID vs. client secret mix-up**: Google's client secrets are formatted
  like `GOCSPX-xxxxxxxxxxxxxxxxxxxxxxxx`; real client IDs look like
  `123456789-abcdefg.apps.googleusercontent.com`. If sign-in fails with Google's
  own *"Error 401: invalid_client" / "The OAuth client was not found"* page, check
  the failing redirect URL's own `client_id` query parameter directly — if it
  starts with `GOCSPX-`, the secret got pasted into the client-ID slot by mistake
  when copying both values off the same Google Cloud Console screen.
- **GCP project-creation permissions mirror the GitHub org problem from Step 6.**
  Creating a new GCP project under an org can be blocked by a
  `resourcemanager.projects.create` permission restriction on specific
  folders — the same shape of blocker as the GitHub App org-permission issue,
  just on Google's side. If that happens and there's already an existing
  (even personal/sandbox) GCP project available, it's fine to create a **new,
  separate OAuth client** inside that existing project as a pragmatic stopgap —
  one project can hold multiple OAuth clients. Don't reuse the same client
  that's already used for local dev, though: keep local and production as
  separate clients/secrets, so rotating one doesn't break the other.
- Flag (don't necessarily block on) the governance risk if the stopgap project is
  personally owned rather than org-managed — production auth depending on one
  person's personal GCP project is a real continuity risk for anything other than
  a short-term stopgap, worth a follow-up to migrate once proper org access comes
  through.
- The redirect URI registered with Google must be `https://` (or
  `http://localhost` for local dev only) — Google enforces this itself,
  unconditionally, regardless of who the app's audience/allowed-domains list
  permits. Widening who's allowed to sign in does not relax this requirement; it's
  a separate, protocol-level rule that has nothing to do with authorization scope.

## A general habit worth keeping: re-check security advisories against actual dependencies, not assumptions

When a security concern comes up that's framed in terms of "my colleague's app had
this" or "I read about this CVE," the right response is to check the *target* app's
actual dependency tree and code (installed package versions, what libraries are
imported, whether untrusted input ever flows through the component in question) —
not to assume shared infrastructure implies shared exposure, and not to assume
exposure just because a library name matches. Most CVEs require a specific usage
pattern (e.g. "decompresses attacker-controlled data") that a given app may not
actually exercise at all.

# Deploying Twiggy to AWS EC2 + DuckDNS

One EC2 instance runs three containers: `caddy` (HTTPS via Let's Encrypt), `app` (FastAPI REST + MCP at
`/mcp` + Genie) and `db` (Postgres 16). The web app goes on Vercel separately (Task 13).

Cost: an Elastic IP / public IPv4 is about $3.6/month and the instance is covered by your credits or the
free tier. Check the date your student credits (or AWS Free Plan account) expire, and make sure it's after
the evaluation.

## 1. Launch the instance (AWS console)

1. **EC2 → Launch instance**
   - Name: `twiggy`
   - AMI: **Ubuntu Server 24.04 LTS**, 64-bit (x86)
   - Type: **t3.micro** (free-tier eligible) or t3.small if your credits allow (more headroom for builds)
   - Key pair: create one, download the `.pem` (the commands below assume `~/Downloads/twiggy-key.pem`; run `chmod 400` on it first)
   - Network: allow **SSH from My IP**, **HTTP from anywhere**, **HTTPS from anywhere**
   - Storage: 20 GB gp3
2. **EC2 → Elastic IPs → Allocate**, then **Associate** it with the instance. Note the IP.

## 2. Point DuckDNS at it

1. Sign in at <https://www.duckdns.org>, create a subdomain (e.g. `twiggy-anish`).
2. Set its **current ip** to the Elastic IP and click **update ip**.
3. Check from your laptop: `dig +short twiggy-anish.duckdns.org` prints the Elastic IP.

## 3. Prepare the server

```bash
ssh -i ~/Downloads/twiggy-key.pem ubuntu@<ELASTIC_IP>

# 2 GB swap (t3.micro has 1 GB RAM)
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# Docker Engine + compose plugin
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu && exit   # log out so the group change applies
```

## 4. Copy the code

The public GitHub repo isn't created yet, so copy the working tree from your laptop (run in the repo root):

```bash
rsync -az --delete -e "ssh -i ~/Downloads/twiggy-key.pem" \
  --exclude .git --exclude .tools --exclude .kiro --exclude '**/.venv' --exclude .env \
  --exclude deploy/.env.prod --exclude 'web/node_modules' --exclude 'web/.next' \
  ./ ubuntu@<ELASTIC_IP>:~/twiggy/
```

(After the repo is public you can `git clone` on the server instead.)

## 5. Configure secrets on the server

```bash
ssh -i ~/Downloads/twiggy-key.pem ubuntu@<ELASTIC_IP>
cd ~/twiggy
cp deploy/.env.prod.example deploy/.env.prod
python3 -c "import secrets; print('JWT_SECRET=' + secrets.token_hex(32)); print('POSTGRES_PASSWORD=' + secrets.token_hex(16))"
nano deploy/.env.prod     # set DOMAIN, WEB_ORIGIN, JWT_SECRET, POSTGRES_PASSWORD, GEMINI_API_KEY
chmod 600 deploy/.env.prod
```

`WEB_ORIGIN` can be a placeholder like `https://example.vercel.app` until the Vercel app exists.

## 6. Start the stack and seed the catalogue

```bash
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod up -d --build
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod logs -f app caddy   # Ctrl+C to stop
# Migrations run automatically on start. Seed once (idempotent, safe to re-run):
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod exec app python /srv/scripts/seed_data.py
```

Caddy gets the certificate within a minute. Then from your laptop:

```bash
curl https://twiggy-anish.duckdns.org/healthz
backend/.venv/bin/python scripts/smoke_remote.py --base-url https://twiggy-anish.duckdns.org
```

## 7. Nightly backup

```bash
mkdir -p ~/backups
( crontab -l 2>/dev/null; echo '30 3 * * * cd ~/twiggy && docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod exec -T db pg_dump -U twiggy twiggy | gzip > ~/backups/twiggy-$(date +\%F).sql.gz && find ~/backups -mtime +7 -delete' ) | crontab -
```

## Updating

Re-run the rsync from step 4, then `docker compose ... up -d --build`. Keep `--exclude deploy/.env.prod`
in the rsync: the file exists only on the server, and `--delete` would remove it otherwise.

## 8. Redeploy Tasks 10–22 and deploy the web app (Vercel)

The server runs Tasks 1–9 code. Steps 8.1–8.3 update it; 8.4–8.5 put `web/` on Vercel and allow its origin.

What Tasks 10–22 change on the server:
- **Migration** `b7c1e2d4a9f0_group_carts` (Task 21: group cart tables). It runs automatically on start
  (`alembic upgrade head` in `entrypoint.sh`). No re-seed is needed; the seed data didn't change.
- **Env vars:** `GEMINI_MODEL` must be `gemini-3.5-flash-lite` (`gemini-2.5-flash` returns 404 for new keys).
  New optional `SUGGESTIONS_ENABLED` and `WEATHER_ENABLED` (Task 20, Open-Meteo, no key) default to `true`
  and aren't passed by the compose file, so nothing to set. The server needs outbound HTTPS to
  `api.open-meteo.com` (the default security group allows all outbound traffic).

### 8.1 Copy the new code (laptop, repo root)

```bash
rsync -az --delete -e "ssh -i ~/Downloads/twiggy-key.pem" \
  --exclude .git --exclude .tools --exclude .kiro --exclude '**/.venv' --exclude .env \
  --exclude deploy/.env.prod \
  --exclude 'web/node_modules' --exclude 'web/.next' --exclude 'web/test-results' \
  ./ ubuntu@3.111.236.189:~/twiggy/
```

### 8.2 Set the model and back up the database (server)

```bash
ssh -i ~/Downloads/twiggy-key.pem ubuntu@3.111.236.189
cd ~/twiggy
ls -l deploy/.env.prod     # must still exist; if not, recreate it as in step 5

# Back up before the migration
mkdir -p ~/backups
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod exec -T db \
  pg_dump -U twiggy twiggy | gzip > ~/backups/twiggy-pre-redeploy-$(date +%F).sql.gz
ls -lh ~/backups

# GEMINI_MODEL=gemini-3.5-flash-lite (replace the line, or add it if missing)
grep -q '^GEMINI_MODEL=' deploy/.env.prod \
  && sed -i 's/^GEMINI_MODEL=.*/GEMINI_MODEL=gemini-3.5-flash-lite/' deploy/.env.prod \
  || echo 'GEMINI_MODEL=gemini-3.5-flash-lite' >> deploy/.env.prod
grep -E '^(DOMAIN|WEB_ORIGIN|GEMINI_MODEL)=' deploy/.env.prod
grep -c '^GEMINI_API_KEY=.\+' deploy/.env.prod   # must print 1 (Genie needs the key)
```

### 8.3 Rebuild and restart (server)

```bash
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod up -d --build
sleep 15
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod ps          # app: healthy
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod logs --tail 30 app
# The log should show: Running upgrade fd0e9a73739c -> b7c1e2d4a9f0
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod exec app \
  sh -c 'cd /srv/backend && alembic current'                                             # b7c1e2d4a9f0 (head)
curl -s https://twiggy-anish.duckdns.org/healthz; echo                                   # {"status":"ok"}
```

### 8.4 Deploy `web/` to Vercel (browser)

1. <https://vercel.com/new> → **Import** the project. Without a GitHub repo, use the CLI instead (below).
2. **Root Directory:** `web`. Framework preset: **Next.js** (build `npm run build`, defaults are fine).
3. **Environment Variables:** `NEXT_PUBLIC_API_BASE_URL` = `https://twiggy-anish.duckdns.org`
   (all environments). It is baked in at build time, so set it before the first build; if you change it
   later, redeploy.
4. **Deploy**, then note the production URL, e.g. `https://twiggy-genie.vercel.app`.

CLI alternative (laptop, repo root; needs Node 20+):

```bash
cd web
npx vercel@latest login
npx vercel@latest link                   # create a new project; it uses the current folder (web/) as root
npx vercel@latest env add NEXT_PUBLIC_API_BASE_URL production   # paste https://twiggy-anish.duckdns.org
npx vercel@latest --prod                 # prints the production URL
```

### 8.5 Allow the Vercel origin on the server

```bash
ssh -i ~/Downloads/twiggy-key.pem ubuntu@3.111.236.189
cd ~/twiggy
VERCEL_URL=https://twiggy-genie.vercel.app      # your production URL, no trailing slash
sed -i "s|^WEB_ORIGIN=.*|WEB_ORIGIN=$VERCEL_URL|" deploy/.env.prod
grep '^WEB_ORIGIN=' deploy/.env.prod
# `up -d` recreates the app with the new env (`restart` would keep the old value)
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod up -d
sleep 10
curl -s -D - -o /dev/null -X OPTIONS https://twiggy-anish.duckdns.org/api/profile \
  -H "Origin: $VERCEL_URL" -H 'Access-Control-Request-Method: GET' | grep -i access-control-allow-origin
# expect: access-control-allow-origin: <your Vercel URL>
```

`WEB_ORIGIN` takes a comma-separated list if you also want to allow a custom domain.

### 8.6 Check (laptop)

```bash
backend/.venv/bin/python scripts/smoke_remote.py --base-url https://twiggy-anish.duckdns.org
```

Then open the Vercel URL: sign up or log in, ask Genie for food, and check that a preview card appears.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `app` keeps restarting; log shows `password authentication failed for user "twiggy"` | `POSTGRES_PASSWORD` changed after the first start (the data volume keeps the old one). Fix: `docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod exec db psql -U twiggy -c "ALTER USER twiggy WITH PASSWORD '$(grep '^POSTGRES_PASSWORD=' deploy/.env.prod \| cut -d= -f2-)';"` then `restart app` |
| `421 Misdirected Request` from `/mcp` | `DOMAIN` in `.env.prod` doesn't match the hostname you're calling |
| `403 Invalid Origin` from `/mcp` in a browser | add the site to `WEB_ORIGIN` (comma-separated) |
| Caddy keeps retrying the certificate | DuckDNS IP not updated yet, or ports 80/443 not open in the security group |
| `docker build` killed | out of memory: check the swapfile is on (`swapon --show`) |

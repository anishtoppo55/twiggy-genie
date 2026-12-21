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
  --exclude 'web/node_modules' --exclude 'web/.next' \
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

Re-run the rsync from step 4, then `docker compose ... up -d --build`.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `app` keeps restarting; log shows `password authentication failed for user "twiggy"` | `POSTGRES_PASSWORD` changed after the first start (the data volume keeps the old one). Fix: `docker compose -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod exec db psql -U twiggy -c "ALTER USER twiggy WITH PASSWORD '$(grep '^POSTGRES_PASSWORD=' deploy/.env.prod \| cut -d= -f2-)';"` then `restart app` |
| `421 Misdirected Request` from `/mcp` | `DOMAIN` in `.env.prod` doesn't match the hostname you're calling |
| `403 Invalid Origin` from `/mcp` in a browser | add the site to `WEB_ORIGIN` (comma-separated) |
| Caddy keeps retrying the certificate | DuckDNS IP not updated yet, or ports 80/443 not open in the security group |
| `docker build` killed | out of memory: check the swapfile is on (`swapon --show`) |

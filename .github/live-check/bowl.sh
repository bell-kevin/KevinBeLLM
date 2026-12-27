# The whole way: a small real model, the real search service and real pages.
(cd infra/search && cp .env.example .env && sed -i "s/^SEARXNG_SECRET=.*/SEARXNG_SECRET=$(openssl rand -hex 32)/; s/^LOCAL_UID=.*/LOCAL_UID=$(id -u)/; s/^LOCAL_GID=.*/LOCAL_GID=$(id -g)/" .env && docker compose --env-file .env -p s up --detach 2>&1 | tail -1)
sleep 15
python .github/live-check/searches.py services/assistant-web

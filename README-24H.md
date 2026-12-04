# Bot 24h de verdade — @caiobbi.bsky.social

O GitHub Actions só faz tick a cada 30 min (na prática, umas 3x por dia)
e morre entre os ticks. Pra rodar 24h, usa o `daemon.py`: ele roda
`tick.py` em loop, com auto-restart, e o `state.json` fica no disco
do servidor — não depende do PUT no GitHub.

## O que precisa (secrets, nunca commitar)

- `BSKY_HANDLE=caiobbi.bsky.social`
- `BSKY_APP_PASSWORD=<app password do Bluesky>`
- Opcional: `GITHUB_TOKEN` + `GITHUB_REPOSITORY=LH434534/bluesky-his08-bot`
  pra sincronizar o state no repo. Sem isso, o state fica só local.

## Opção A — Fly.io (grátis, 1 máquina shared)

```bash
flyctl auth login
flyctl launch --no-deploy --name bsky-caio-bot --region gru
flyctl secrets set BSKY_HANDLE=caiobbi.bsky.social BSKY_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
flyctl deploy
flyctl logs
```

## Opção B — Render (worker)

Cria um Worker a partir do repo, com `render.yaml` já no repo.
Coloca `BSKY_HANDLE` e `BSKY_APP_PASSWORD` em Environment.
Start: `python3 daemon.py`.

## Opção C — VPS qualquer (Ubuntu, systemd)

```bash
git clone https://github.com/LH434534/bluesky-his08-bot.git /opt/bsky-caio-bot
cd /opt/bsky-caio-bot && pip install -r requirements.txt
printf 'BSKY_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx\n' | sudo tee /etc/bsky-caio-bot.env
sudo cp bsky-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now bsky-bot
sudo journalctl -u bsky-bot -f
```

## Como o daemon se comporta

- Tick a cada 30 min + jitter 0-10 min
- exit 0: espera o intervalo normal
- exit 1 (login / erro real): espera 30 min e tenta de novo
- exit 2 (rate limit): espera 60 min
- Crash: espera 5 min e recomeça, nunca sai sozinho
- Anti-spam do `config.json` continua valendo: teto de likes,
  replies, posts e follows por dia/hora, burst e circuit breaker.

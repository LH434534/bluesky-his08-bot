#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""daemon.py — bot Bluesky 24h de verdade.

Roda tick.py em loop, para sempre, com auto-restart:
  - a cada 30 min (com jitter de 0-10 min, igual humano)
  - se o tick sair com 0: espera o intervalo normal
  - se sair com 1 (erro real, ex.: login): espera 30 min e tenta de novo
  - se sair com 2 (rate limit / estado indisponível): espera 60 min
  - se o processo morrer / crashar: espera 5 min e recomeça
  - nunca sai sozinho: só para com SIGTERM / SIGINT

Estado fica no disco do servidor (state.json local), não depende
do PUT no GitHub a cada tick — isso resolve o state congelado
que o Actions tinha desde 06/11. O tick ainda tenta sincronizar
o state no repo quando tem GITHUB_TOKEN, mas não morre se falhar.

Variáveis de ambiente (nunca commitar valores):
  BSKY_HANDLE, BSKY_APP_PASSWORD — credencial do Bluesky, OU sessão salva
  em ~/.config/bsky-bot/session.json via scripts/login_once.py (refresh token)
  GITHUB_TOKEN, GITHUB_REPOSITORY — opcional, p/ sync do state
  DAEMON_INTERVAL_MIN — intervalo entre ticks (padrão 30)
  DAEMON_JITTER_MIN — jitter extra (padrão 10)
"""
import json
import os
import random
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
INTERVAL_MIN = float(os.environ.get("DAEMON_INTERVAL_MIN", "30"))
JITTER_MIN = float(os.environ.get("DAEMON_JITTER_MIN", "10"))
TICK_CMD = os.environ.get("DAEMON_TICK_CMD", f"{sys.executable} tick.py")

STOP = False


def log(msg):
    ts = datetime.now(timezone.utc).isoformat()
    print(f"[daemon {ts}] {msg}", flush=True)


def _stop(signum, frame):
    global STOP
    log(f"sinal {signum} recebido, parando após o tick atual")
    STOP = True


signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)


def _session_path():
    return os.environ.get("BSKY_SESSION_PATH") or os.path.join(
        os.path.expanduser("~"), ".config", "bsky-bot", "session.json")


def has_credentials():
    """True se dá pra logar: senha no env OU sessão salva por refresh token.

    O daemon aceita sessão-só (login_once.py já criou session.json) para
    não exigir a senha no ambiente do serviço — o tick também aceita.
    """
    if not os.environ.get("BSKY_HANDLE"):
        return False
    if os.environ.get("BSKY_APP_PASSWORD"):
        return True
    try:
        with open(_session_path(), encoding="utf-8") as f:
            return bool(json.load(f).get("refreshJwt"))
    except Exception:
        return False


def run_tick():
    log("iniciando tick")
    start = time.time()
    try:
        proc = subprocess.run(
            TICK_CMD, shell=True, cwd=BASE,
            env={**os.environ},
        )
        code = proc.returncode
    except Exception as e:
        log(f"tick crashou ao iniciar: {e!r}")
        return 5 * 60, 1
    mins = (time.time() - start) / 60
    log(f"tick terminou em {mins:.1f} min, exit={code}")
    if code == 0:
        wait = (INTERVAL_MIN + random.uniform(0, JITTER_MIN)) * 60
    elif code == 2:
        wait = 60 * 60
        log("exit 2 (rate limit / estado) — esperando 60 min")
    else:
        wait = 30 * 60
        log("exit 1 (erro real, ex.: login) — esperando 30 min e tentando de novo")
    return wait, code


def main():
    if not has_credentials():
        log("FALTANDO credenciais — defina BSKY_HANDLE + BSKY_APP_PASSWORD "
            "ou rode scripts/login_once.py para criar a sessão — abortando")
        sys.exit(2)
    log(f"daemon 24h iniciado, intervalo {INTERVAL_MIN} min + jitter {JITTER_MIN} min")
    while not STOP:
        wait, _code = run_tick()
        if STOP:
            break
        # espera em fatias de 10s para reagir rápido ao SIGTERM
        end = time.time() + wait
        while time.time() < end and not STOP:
            time.sleep(min(10, end - time.time()))
    log("daemon parado")
    sys.exit(0)


if __name__ == "__main__":
    main()

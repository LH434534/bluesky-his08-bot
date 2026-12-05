#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""login_once.py — login único do bot Bluesky (uso local, uma vez só).

Lê a App Password do stdin via getpass (nunca de argumento, arquivo ou
variável de ambiente) e faz createSession. Grava SÓ o refresh token em
~/.config/bsky-bot/session.json (0600, dir 0700). Depois disso o tick
usa refreshSession e nunca mais precisa da senha.

Uso:
    BSKY_HANDLE=caiobbi.bsky.social python3 scripts/login_once.py
    # digite a App Password quando pedir (não aparece na tela, não fica
    # no histórico do shell nem em nenhum arquivo)
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bluesky_agent as ba


def main():
    handle = os.environ.get("BSKY_HANDLE", "").strip()
    if not handle:
        print("Defina BSKY_HANDLE (ex.: BSKY_HANDLE=caiobbi.bsky.social "
              "python3 scripts/login_once.py)")
        return 1
    password = getpass.getpass("App Password do Bluesky (não aparece na tela): ")
    if not password:
        print("Senha vazia — abortando.")
        return 1
    client = ba.BskyClient({"handle": handle, "app_password": password})
    did = client.login(force_password=True)
    print(f"[ok] login feito. did={did}")
    print(f"[ok] refresh token salvo em {ba.SESSION_PATH} (0600).")
    print("A senha NÃO foi salva em lugar nenhum; os próximos ticks usam refreshSession.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/base.py — classe base de todos os agentes do bot.

Regra de ouro: um agente NUNCA deixa exceção vazar. O método run() captura
qualquer erro, registra e devolve um dict com ok=False, para o coordenador
(ou o tick) seguir com os outros agentes.
"""


class Agent:
    """Base de agente: nome, log() e run() à prova de explosão."""

    def __init__(self, name, client=None, ai=None, cfg=None, state=None):
        self.name = name
        self.client = client
        self.ai = ai
        self.cfg = cfg or {}
        self.state = state if isinstance(state, dict) else {}

    def log(self, msg):
        print(f"[{self.name}] {msg}")

    def execute(self, *args, **kwargs):
        """Trabalho do agente. Subclasses implementam. Não chamar direto."""
        raise NotImplementedError(f"{self.__class__.__name__}.execute não implementado")

    def run(self, *args, **kwargs):
        """Roda execute() sem nunca deixar exceção vazar."""
        try:
            result = self.execute(*args, **kwargs)
            return {"agent": self.name, "ok": True, "result": result}
        except Exception as e:  # noqa: BLE001 — agente nunca pode derrubar o tick
            self.log(f"erro: {e}")
            return {"agent": self.name, "ok": False, "error": str(e)}

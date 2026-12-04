#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/engagement_agent.py — Agente de Engajamento.

DECIDE curtir / responder / seguir — não executa a ação em si (o tick já
faz isso com os próprios controles). Todas as decisões respeitam os limites
de config.json -> anti_spam: ele LÊ os limites do config, nunca inventa
novos. Se o limite do dia/hora já estourou, a decisão é "skip".
"""
from agents.base import Agent


class EngagementAgent(Agent):
    """Decide interações respeitando os limites anti-spam do config."""

    def __init__(self, client=None, ai=None, cfg=None, state=None):
        super().__init__("engagement", client=client, ai=ai, cfg=cfg, state=state)

    def limits(self):
        """Limites anti-spam lidos do config.json (nunca inventados)."""
        return dict(self.cfg.get("anti_spam", {}) or {})

    def _count(self, key):
        try:
            return int(self.state.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def should_like(self, post=None):
        """True se ainda cabe um like dentro dos limites do config."""
        lim = self.limits()
        if self._count("likes_today") >= int(lim.get("max_likes_per_day", 300)):
            return {"action": "skip", "reason": "limite de likes do dia atingido"}
        if self._count("likes_hour") >= int(lim.get("max_likes_per_hour", 60)):
            return {"action": "skip", "reason": "limite de likes da hora atingido"}
        return {"action": "like", "reason": "dentro dos limites anti-spam"}

    def should_reply(self, post=None):
        """True se ainda cabe uma resposta dentro dos limites do config."""
        lim = self.limits()
        if self._count("replies_today") >= int(lim.get("max_replies_per_day", 100)):
            return {"action": "skip", "reason": "limite de replies do dia atingido"}
        if self._count("replies_hour") >= int(lim.get("max_replies_per_hour", 25)):
            return {"action": "skip", "reason": "limite de replies da hora atingido"}
        return {"action": "reply", "reason": "dentro dos limites anti-spam"}

    def should_follow(self, author_did=None):
        """True se ainda cabe um follow dentro dos limites do config."""
        lim = self.limits()
        if self._count("follows_today") >= int(lim.get("max_follows_per_day", 15)):
            return {"action": "skip", "reason": "limite de follows do dia atingido"}
        if author_did and author_did in (self.state.get("authors_today") or []):
            return {"action": "skip", "reason": "autor já interagido hoje"}
        return {"action": "follow", "reason": "dentro dos limites anti-spam"}

    def execute(self, post=None, author_did=None):
        decision = {
            "like": self.should_like(post),
            "reply": self.should_reply(post),
            "follow": self.should_follow(author_did),
            "limits": {
                "max_likes_per_day": self.limits().get("max_likes_per_day"),
                "max_replies_per_day": self.limits().get("max_replies_per_day"),
                "max_follows_per_day": self.limits().get("max_follows_per_day"),
            },
        }
        self.log(f"decisão: like={decision['like']['action']} reply={decision['reply']['action']} follow={decision['follow']['action']}")
        return decision

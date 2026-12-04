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

    def maybe_comeback(self, post_text, author_did=None):
        """Se o texto for um ataque ao bot, devolve a decisao de responder
        com comeback viral (respeitando o teto diario do config). Se nao for
        ataque, ou o teto estourou, ou nao gerou texto: skip."""
        if not post_text:
            return {"action": "skip", "reason": "sem texto"}
        hostile = False
        if self.ai is not None and hasattr(self.ai, "_is_hostile"):
            hostile = bool(self.ai._is_hostile(post_text))
        else:
            t = post_text.lower()
            hostile = any(m in t for m in (
                "lixo", "otário", "otario", "idiota", "burro", "ridículo",
                "nojento", "escroto", "babaca", "imbecil", "fdp", "vsf",
                "vai se foder", "cala a boca", "ninguém liga", "cringe",
            ))
        if not hostile:
            return {"action": "skip", "reason": "não é ataque"}
        cfg = self.cfg.get("comeback", {}) or {}
        if self._count("comebacks_today") >= int(cfg.get("max_per_day", 20)):
            return {"action": "skip", "reason": "limite de comebacks do dia atingido"}
        text = ""
        if self.ai is not None and hasattr(self.ai, "generate_comeback"):
            try:
                text = self.ai.generate_comeback(post_text) or ""
            except Exception:
                text = ""
        if not text:
            return {"action": "skip", "reason": "sem comeback gerado"}
        return {"action": "reply_comeback", "text": text,
                "reason": "ataque detectado, resposta viral"}

    def execute(self, post=None, author_did=None):
        post_text = ""
        if isinstance(post, dict):
            post_text = post.get("text", "") or ""
        decision = {
            "like": self.should_like(post),
            "reply": self.should_reply(post),
            "follow": self.should_follow(author_did),
            "comeback": self.maybe_comeback(post_text, author_did),
            "limits": {
                "max_likes_per_day": self.limits().get("max_likes_per_day"),
                "max_replies_per_day": self.limits().get("max_replies_per_day"),
                "max_follows_per_day": self.limits().get("max_follows_per_day"),
            },
        }
        self.log(f"decisão: like={decision['like']['action']} reply={decision['reply']['action']} follow={decision['follow']['action']}")
        return decision

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/content_agent.py — Agente de Conteúdo.

Gera posts, bio e textos na voz do Caio, usando o ai_engine (AIEngine).
Ele só GERA texto — quem publica é o tick (safe_post). Se a IA estiver
indisponível, devolve texto vazio e o tick usa o fallback dele.
"""
from agents.base import Agent


class ContentAgent(Agent):
    """Gera conteúdo (posts e bio) na persona do Caio."""

    def __init__(self, client=None, ai=None, cfg=None, state=None):
        super().__init__("content", client=client, ai=ai, cfg=cfg, state=state)

    def generate_post(self, topic=None):
        """Gera um post. Com topic, comenta o assunto; sem topic, post livre."""
        if self.ai is None:
            return ""
        try:
            if topic:
                gen = getattr(self.ai, "generate_topic_post", None)
                if callable(gen):
                    return (gen(topic) or "").strip()
            gen = getattr(self.ai, "generate_post", None)
            if callable(gen):
                return (gen() or "").strip()
        except Exception as e:
            self.log(f"generate_post falhou: {e}")
        return ""

    def generate_bio(self):
        """Gera a bio (a bio safada fixa do ai_engine)."""
        if self.ai is None:
            return ""
        try:
            gen = getattr(self.ai, "generate_bio", None)
            if callable(gen):
                return (gen() or "").strip()
        except Exception as e:
            self.log(f"generate_bio falhou: {e}")
        return ""

    def execute(self, topic=None):
        post = self.generate_post(topic=topic)
        bio = self.generate_bio()
        self.log(f"post gerado ({len(post)} chars), bio ({len(bio)} chars)")
        return {"post": post, "bio": bio, "topic": topic}

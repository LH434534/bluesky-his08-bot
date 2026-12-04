#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/growth_agent.py — Agente de Crescimento.

Estratégia viral: psicologia, engenharia social, tendências. Ele observa o
histórico de seguidores do state (followers_history) e as taxas do config
(autonomy) e sugere a próxima ação de maior impacto. Ele só SUGERE — quem
executa é o tick / os outros agentes.
"""
from agents.base import Agent


class GrowthAgent(Agent):
    """Sugere a próxima ação de maior impacto para crescer o perfil."""

    def __init__(self, client=None, ai=None, cfg=None, state=None):
        super().__init__("growth", client=client, ai=ai, cfg=cfg, state=state)

    def follower_trend(self):
        """Tendência de seguidores: último dia vs. dia anterior (0 se sem dados)."""
        hist = self.state.get("followers_history") or {}
        if not isinstance(hist, dict) or len(hist) < 2:
            return 0
        days = sorted(hist.keys())
        try:
            return int(hist[days[-1]] or 0) - int(hist[days[-2]] or 0)
        except (TypeError, ValueError):
            return 0

    def suggest_next_action(self):
        """Devolve a próxima ação de maior impacto + o motivo."""
        trend = self.follower_trend()
        auto = self.cfg.get("autonomy", {}) or {}
        voice = self.cfg.get("voice", {}) or {}
        if trend < 0:
            # perfil perdendo seguidor: aposta em trend + voz (formato que mais engaja)
            return {
                "action": "post_trending",
                "reason": "seguidores caindo, apostar em assunto em alta com gancho emocional nos 3 primeiros segundos",
                "follower_trend": trend,
            }
        if voice.get("enabled") and float(voice.get("prob", 0) or 0) > 0:
            return {
                "action": "post_voice",
                "reason": "crescimento estável, voz (áudio em vídeo) é o formato de maior engajamento do momento",
                "follower_trend": trend,
            }
        if float(auto.get("extra_post_prob", 0) or 0) >= 0.5:
            return {
                "action": "reply_niche",
                "reason": "responder no nicho com psicologia social (reciprocidade + pertencimento) converte seguidor em fã",
                "follower_trend": trend,
            }
        return {
            "action": "follow_back",
            "reason": "retribuir follow (prova social + reciprocidade) para transformar seguidor em brother",
            "follower_trend": trend,
        }

    def execute(self):
        suggestion = self.suggest_next_action()
        self.log(f"próxima ação: {suggestion['action']} — {suggestion['reason']}")
        return suggestion

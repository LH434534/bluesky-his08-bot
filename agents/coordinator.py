#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/coordinator.py — MultiAgentCoordinator.

Roda os agentes em ordem: auto-cura → conteúdo → engajamento → crescimento
→ DM → voz → imagem. A auto-cura roda PRIMEIRO para o tick já começar
saudável. Cada agente roda dentro de try/except (e o próprio Agent.run()
também captura tudo), então nenhum agente pode derrubar o tick. Devolve um
relatório dict {nome_do_agente: resultado/erro}.
"""
from agents.base import Agent
from agents.self_healing_agent import SelfHealingAgent
from agents.content_agent import ContentAgent
from agents.engagement_agent import EngagementAgent
from agents.growth_agent import GrowthAgent
from agents.dm_agent import DMAgent
from agents.voice_agent import VoiceAgent
from agents.image_agent import ImageAgent


class MultiAgentCoordinator:
    """Coordena os agentes do bot, um de cada vez, sem deixar ninguém quebrar o tick."""

    AGENT_CLASSES = (SelfHealingAgent, ContentAgent, EngagementAgent, GrowthAgent, DMAgent, VoiceAgent, ImageAgent)

    def __init__(self, client=None, ai=None, cfg=None, state=None, agents=None):
        self.client = client
        self.ai = ai
        self.cfg = cfg or {}
        self.state = state if isinstance(state, dict) else {}
        if agents is not None:
            self.agents = list(agents)
        else:
            self.agents = [
                cls(client=client, ai=ai, cfg=self.cfg, state=self.state)
                for cls in self.AGENT_CLASSES
            ]

    def run_all(self, topic=None):
        """Roda todos os agentes em ordem e devolve {agente: resultado/erro}."""
        report = {}
        for agent in self.agents:
            try:
                if isinstance(agent, ContentAgent):
                    report[agent.name] = agent.run(topic=topic)
                else:
                    report[agent.name] = agent.run()
            except Exception as e:  # noqa: BLE001 — coordenador nunca pode explodir
                print(f"[coordinator] agente {getattr(agent, 'name', '?')} explodiu: {e}")
                report[getattr(agent, "name", "?")] = {
                    "agent": getattr(agent, "name", "?"),
                    "ok": False,
                    "error": str(e),
                }
        ok = sum(1 for v in report.values() if isinstance(v, dict) and v.get("ok"))
        print(f"[coordinator] {ok}/{len(report)} agentes ok")
        return report

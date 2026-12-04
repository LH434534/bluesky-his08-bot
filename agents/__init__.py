#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents — sistema multi-agente do bot @caiobbi.bsky.social.

Cada agente tem uma especialidade e roda dentro do MultiAgentCoordinator.
Nenhum agente pode derrubar o tick: tudo é executado dentro de try/except
(ver agents/base.py e agents/coordinator.py).
"""
from agents.base import Agent
from agents.self_healing_agent import SelfHealingAgent
from agents.content_agent import ContentAgent
from agents.engagement_agent import EngagementAgent
from agents.growth_agent import GrowthAgent
from agents.dm_agent import DMAgent
from agents.voice_agent import VoiceAgent
from agents.image_agent import ImageAgent
from agents.coordinator import MultiAgentCoordinator

__all__ = [
    "Agent",
    "SelfHealingAgent",
    "ContentAgent",
    "EngagementAgent",
    "GrowthAgent",
    "DMAgent",
    "VoiceAgent",
    "ImageAgent",
    "MultiAgentCoordinator",
]

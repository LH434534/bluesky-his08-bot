#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests_agents.py — testes do sistema multi-agente (sem rede).

Cobre:
  - base: Agent.run() captura exceção e nunca vaza
  - content: gera texto via AIEngine (stub)
  - engagement: respeita os limites de config.json anti_spam
  - growth: suggest_next_action() devolve ação + motivo
  - dm: NUNCA envia primeiro, só responde DM recebida, com dedupe por id
  - voice: desativado no config retorna sem erro; ativo sem tts retorna erro limpo
  - coordinator: sobrevive a agente que explode e devolve relatório

Rode com:  python3 tests_agents.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from agents.base import Agent
from agents.content_agent import ContentAgent
from agents.engagement_agent import EngagementAgent
from agents.growth_agent import GrowthAgent
from agents.dm_agent import DMAgent
from agents.voice_agent import VoiceAgent
from agents.coordinator import MultiAgentCoordinator


class FakeAI:
    def generate_post(self, history=()):
        return "post de teste do Caio 🔥 #teste"

    def generate_topic_post(self, topic, history=()):
        return f"post sobre {topic} 🔥"

    def generate_reply(self, original, history=()):
        return "e aí mano, fala aí 🔥"

    def generate_bio(self, history=()):
        return "bio de teste"


class FakeClient:
    def __init__(self):
        self.did = "did:plc:caio"
        self.jwt = "jwt-fake"


class ExplodingAgent(Agent):
    def __init__(self):
        super().__init__("boom")

    def execute(self, *args, **kwargs):
        raise RuntimeError("boom de propósito")


class TestBaseAgent(unittest.TestCase):
    def test_run_captura_excecao(self):
        agent = ExplodingAgent()
        res = agent.run()
        self.assertFalse(res["ok"])
        self.assertIn("boom", res["error"])

    def test_run_ok(self):
        class Ok(Agent):
            def execute(self):
                return {"x": 1}
        res = Ok("ok").run()
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"], {"x": 1})


class TestContentAgent(unittest.TestCase):
    def test_generate_post(self):
        agent = ContentAgent(ai=FakeAI(), cfg={}, state={})
        text = agent.generate_post()
        self.assertTrue(text)
        self.assertIn("Caio", text)

    def test_generate_post_topic(self):
        agent = ContentAgent(ai=FakeAI(), cfg={}, state={})
        self.assertIn("futebol", agent.generate_post(topic="futebol"))

    def test_generate_bio(self):
        agent = ContentAgent(ai=FakeAI(), cfg={}, state={})
        self.assertEqual(agent.generate_bio(), "bio de teste")

    def test_sem_ia_nao_explode(self):
        agent = ContentAgent(ai=None, cfg={}, state={})
        self.assertEqual(agent.generate_post(), "")
        self.assertEqual(agent.run()["result"]["post"], "")


class TestEngagementAgent(unittest.TestCase):
    def setUp(self):
        self.cfg = {"anti_spam": {
            "max_likes_per_day": 300, "max_likes_per_hour": 60,
            "max_replies_per_day": 100, "max_replies_per_hour": 25,
            "max_follows_per_day": 15,
        }}

    def test_dentro_dos_limites(self):
        agent = EngagementAgent(cfg=self.cfg, state={})
        self.assertEqual(agent.should_like()["action"], "like")
        self.assertEqual(agent.should_reply()["action"], "reply")
        self.assertEqual(agent.should_follow("did:alvo")["action"], "follow")

    def test_limite_likes_dia_estourado(self):
        agent = EngagementAgent(cfg=self.cfg, state={"likes_today": 300})
        self.assertEqual(agent.should_like()["action"], "skip")

    def test_limite_replies_hora_estourado(self):
        agent = EngagementAgent(cfg=self.cfg, state={"replies_hour": 25})
        self.assertEqual(agent.should_reply()["action"], "skip")

    def test_autor_ja_interagido(self):
        agent = EngagementAgent(cfg=self.cfg, state={"authors_today": ["did:alvo"]})
        self.assertEqual(agent.should_follow("did:alvo")["action"], "skip")


class TestGrowthAgent(unittest.TestCase):
    def test_suggest_devolve_acao_e_motivo(self):
        agent = GrowthAgent(cfg={"autonomy": {"extra_post_prob": 0.9}, "voice": {"enabled": True, "prob": 0.3}}, state={})
        s = agent.suggest_next_action()
        self.assertIn("action", s)
        self.assertIn("reason", s)
        self.assertTrue(s["reason"])

    def test_queda_de_seguidores_aposta_em_trend(self):
        state = {"followers_history": {"2026-12-03": 82, "2026-12-04": 80}}
        agent = GrowthAgent(cfg={}, state=state)
        self.assertEqual(agent.suggest_next_action()["action"], "post_trending")


class TestDMAgent(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.state = {}
        self.cfg = {"dm": {"enabled": True, "max_per_tick": 3}}

    def _agent_with_convos(self, convos, messages_by_convo):
        agent = DMAgent(client=self.client, ai=FakeAI(), cfg=self.cfg, state=self.state)
        agent.list_convos = lambda limit=20: convos
        agent.get_messages = lambda cid, limit=10: messages_by_convo.get(cid, [])
        sent = []
        agent.send_message = lambda cid, text: sent.append((cid, text))
        return agent, sent

    def test_nunca_envia_primeiro(self):
        # última mensagem é NOSSA: não pode responder
        convos = [{"id": "c1"}]
        msgs = {"c1": [{"id": "m1", "sender": {"did": "did:plc:caio"}, "text": "oi"}]}
        agent, sent = self._agent_with_convos(convos, msgs)
        res = agent.execute()
        self.assertEqual(res["replied"], 0)
        self.assertEqual(sent, [])

    def test_responde_quem_mandou_primeiro(self):
        convos = [{"id": "c1"}]
        msgs = {"c1": [{"id": "m1", "sender": {"did": "did:plc:outro"}, "text": "e aí Caio"}]}
        agent, sent = self._agent_with_convos(convos, msgs)
        res = agent.execute()
        self.assertEqual(res["replied"], 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "c1")

    def test_dedupe_por_message_id(self):
        convos = [{"id": "c1"}]
        msgs = {"c1": [{"id": "m1", "sender": {"did": "did:plc:outro"}, "text": "e aí"}]}
        agent, sent = self._agent_with_convos(convos, msgs)
        agent.execute()
        agent.execute()
        self.assertEqual(len(sent), 1)

    def test_sem_dm_nao_erro(self):
        agent, sent = self._agent_with_convos([], {})
        res = agent.execute()
        self.assertEqual(res["replied"], 0)
        self.assertEqual(sent, [])

    def test_dm_desativado(self):
        agent = DMAgent(client=self.client, ai=FakeAI(), cfg={"dm": {"enabled": False}}, state={})
        agent.list_convos = lambda limit=20: (_ for _ in ()).throw(AssertionError("não devia listar"))
        res = agent.execute()
        self.assertEqual(res["replied"], 0)


class TestVoiceAgent(unittest.TestCase):
    def test_desativado_retorna_sem_erro(self):
        agent = VoiceAgent(cfg={"voice": {"enabled": False}}, state={})
        res = agent.execute(force=True)
        self.assertIsNone(res["audio"])
        self.assertIn("desativada", res["reason"])

    def test_sem_texto_e_sem_ia(self):
        agent = VoiceAgent(ai=None, cfg={"voice": {"enabled": True, "prob": 1.0}}, state={})
        res = agent.execute(force=True)
        self.assertIsNone(res["audio"])


class TestCoordinator(unittest.TestCase):
    def test_sobrevive_a_agente_que_explode(self):
        coord = MultiAgentCoordinator(
            client=FakeClient(), ai=FakeAI(), cfg={}, state={},
            agents=[ExplodingAgent(), ContentAgent(ai=FakeAI(), cfg={}, state={})],
        )
        report = coord.run_all()
        self.assertFalse(report["boom"]["ok"])
        self.assertTrue(report["content"]["ok"])
        self.assertIn("post", report["content"]["result"])

    def test_ordem_e_relatorio_completo(self):
        coord = MultiAgentCoordinator(
            client=FakeClient(), ai=FakeAI(),
            cfg={"anti_spam": {}, "dm": {"enabled": False}, "voice": {"enabled": False}},
            state={},
        )
        report = coord.run_all()
        self.assertEqual(list(report.keys()), ["content", "engagement", "growth", "dm", "voice"])
        self.assertTrue(all(isinstance(v, dict) and "ok" in v for v in report.values()))


if __name__ == "__main__":
    unittest.main(verbosity=2)

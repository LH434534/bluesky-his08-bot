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
from agents.self_healing_agent import SelfHealingAgent
from agents.content_agent import ContentAgent
from agents.engagement_agent import EngagementAgent
from agents.growth_agent import GrowthAgent
from agents.dm_agent import DMAgent
from agents.voice_agent import VoiceAgent
from agents.image_agent import ImageAgent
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

    def _is_hostile(self, text):
        t = (text or "").lower()
        return any(m in t for m in ("lixo", "idiota", "ninguém liga", "cala a boca"))

    def generate_comeback(self, original, history=()):
        return "calma, respira, que o show é meu e tu tá na plateia 🔥"


class FakeClient:
    def __init__(self):
        self.did = "did:plc:caio"
        self.jwt = "jwt-fake"
        self.auth_error = False
        self.profile = {"displayName": "Caio Gabriel", "description": "bio velha"}
        self.updated_bio = None
        self.login_calls = 0

    def get_profile(self):
        return dict(self.profile)

    def update_profile(self, display_name=None, description=None, avatar_blob=None):
        if description is not None:
            self.updated_bio = description
            self.profile["description"] = description
        return {}

    def login(self):
        self.login_calls += 1
        self.auth_error = False
        return self.did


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
        agent = EngagementAgent(cfg=self.cfg, state={"likes": 300})
        self.assertEqual(agent.should_like()["action"], "skip")

    def test_limite_replies_dia_estourado(self):
        agent = EngagementAgent(cfg=self.cfg, state={"replies": 100})
        self.assertEqual(agent.should_reply()["action"], "skip")

    def test_autor_ja_interagido(self):
        agent = EngagementAgent(cfg=self.cfg, state={"authors_today": ["did:alvo"]})
        self.assertEqual(agent.should_follow("did:alvo")["action"], "skip")


class TestComeback(unittest.TestCase):
    def _agent(self, state=None, cfg=None):
        return EngagementAgent(
            client=FakeClient(), ai=FakeAI(),
            cfg=cfg if cfg is not None else {"anti_spam": {}, "comeback": {"max_per_day": 20}},
            state=state if state is not None else {})

    def test_ataque_gera_comeback(self):
        d = self._agent().maybe_comeback("seu lixo, ninguém liga pra você")
        self.assertEqual(d["action"], "reply_comeback")
        self.assertIn("plateia", d["text"])

    def test_texto_amigavel_nao_gera_comeback(self):
        d = self._agent().maybe_comeback("e aí mano, curti teu post!")
        self.assertEqual(d["action"], "skip")

    def test_teto_diario_bloqueia(self):
        d = self._agent(state={"comebacks": 20}).maybe_comeback("seu lixo")
        self.assertEqual(d["action"], "skip")

    def test_sem_ia_nao_explode(self):
        ag = EngagementAgent(client=FakeClient(), ai=None,
                             cfg={"anti_spam": {}, "comeback": {"max_per_day": 20}}, state={})
        d = ag.maybe_comeback("seu lixo")
        self.assertEqual(d["action"], "skip")

    def test_execute_inclui_comeback(self):
        d = self._agent().execute(post={"text": "seu lixo, ninguém liga"})
        self.assertEqual(d["comeback"]["action"], "reply_comeback")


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
        self.cfg = {"dm": {"enabled": True, "max_per_tick": 3, "reply_prob": 1.0}}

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

    def test_teto_diario_bloqueia(self):
        import datetime
        self.state["dm_date"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        self.state["dms_today"] = 20
        agent, sent = self._agent_with_convos(
            [{"id": "c1"}],
            {"c1": [{"id": "m1", "sender": {"did": "did:plc:outro"}, "text": "e aí"}]})
        res = agent.execute()
        self.assertEqual(res["replied"], 0)
        self.assertEqual(sent, [])

    def test_modo_protecao_bloqueia(self):
        import datetime
        fut = (datetime.datetime.now(datetime.timezone.utc)
               + datetime.timedelta(minutes=30)).isoformat()
        self.state["blocked_until"] = fut
        agent, sent = self._agent_with_convos(
            [{"id": "c1"}],
            {"c1": [{"id": "m1", "sender": {"did": "did:plc:outro"}, "text": "e aí"}]})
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

    def test_video_none_falha_honesta(self):
        import sys
        import types
        mod = types.ModuleType("tts")

        def synthesize(text, out, **kw):
            with open(out, "wb") as f:
                f.write(b"FAKEMP3")

        mod.synthesize = synthesize
        mod.audio_to_video = lambda mp3, cover, mp4: None
        sys.modules["tts"] = mod
        self.addCleanup(lambda: sys.modules.pop("tts", None))
        agent = VoiceAgent(ai=FakeAI(), cfg={"voice": {"enabled": True, "prob": 1.0}}, state={})
        with self.assertRaises(RuntimeError):
            agent.execute(text="fala aí mano", force=True)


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
            cfg={"anti_spam": {}, "dm": {"enabled": False}, "voice": {"enabled": False},
                 "image_gen": {"enabled": False}},
            state={},
        )
        report = coord.run_all()
        self.assertEqual(list(report.keys()),
                         ["self_healing", "content", "engagement", "growth", "dm", "voice", "image"])
        self.assertTrue(all(isinstance(v, dict) and "ok" in v for v in report.values()))
        # auto-cura roda PRIMEIRO
        self.assertEqual(list(report.keys())[0], "self_healing")


class TestImageAgent(unittest.TestCase):
    def setUp(self):
        self.cfg = {"image_gen": {"enabled": True, "model": "flux", "width": 768,
                                  "height": 1024, "prob": 1.0, "nude_prob": 0.0,
                                  "max_per_day": 5}}

    def _stub_image_gen(self, result="ok", fail=False):
        import sys
        import types

        mod = types.ModuleType("image_gen")

        def _write(out_path):
            with open(out_path, "wb") as f:
                f.write(b"FAKEJPEG" * 1000)
            return out_path

        def generate(prompt, out_path, **kw):
            if fail:
                raise RuntimeError("pollinations 503")
            return None if result == "none" else _write(out_path)

        def generate_nude_selfie(post_text="", out_path="caio_nude.jpg", **kw):
            if fail:
                raise RuntimeError("pollinations 503")
            return None if result == "none" else _write(out_path)

        mod.generate = generate
        mod.generate_nude_selfie = generate_nude_selfie
        sys.modules["image_gen"] = mod
        self.addCleanup(lambda: sys.modules.pop("image_gen", None))

    def test_geracao_falha_retorna_none_sem_explodir(self):
        self._stub_image_gen(result="none")
        agent = ImageAgent(cfg=self.cfg, state={})
        self.assertIsNone(agent.generate_image(text="teste", force=True))
        self.assertTrue(agent.run(force=True)["ok"])

    def test_excecao_na_geracao_vira_none(self):
        self._stub_image_gen(fail=True)
        agent = ImageAgent(cfg=self.cfg, state={})
        self.assertIsNone(agent.generate_image(text="teste", force=True))

    def test_geracao_ok_devolve_path_e_nude_false(self):
        self._stub_image_gen(result="ok")
        agent = ImageAgent(cfg=self.cfg, state={})
        res = agent.generate_image(text="teste", force=True)
        self.assertTrue(res["path"].endswith("caio_img.jpg"))
        self.assertFalse(res["nude"])
        self.assertGreater(res["bytes"], 0)

    def test_nude_prob_zero_nunca_gra_nude(self):
        self._stub_image_gen(result="ok")
        cfg = {"image_gen": dict(self.cfg["image_gen"], nude_prob=0.0)}
        # 10 sorteios: com o bug antigo (0.0 virando 0.3) ~97% de chance
        # de pelo menos um sair nude; com o fix é sempre False.
        for _ in range(10):
            agent = ImageAgent(cfg=cfg, state={})
            res = agent.generate_image(text="teste", force=True)
            self.assertIsNotNone(res)
            self.assertFalse(res["nude"])
            self.assertTrue(res["path"].endswith("caio_img.jpg"))

    def test_generate_nude_marca_nude_true(self):
        self._stub_image_gen(result="ok")
        agent = ImageAgent(cfg=self.cfg, state={})
        res = agent.generate_nude(text="teste", force=True)
        self.assertTrue(res["nude"])
        self.assertTrue(res["path"].endswith("caio_nude.jpg"))

    def test_limite_diario_bloqueia(self):
        self._stub_image_gen(result="ok")
        import datetime
        today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        state = {"images_day": today, "images_today": 5}
        agent = ImageAgent(cfg=self.cfg, state=state)
        self.assertIsNone(agent.generate_image(text="teste", force=True))

    def test_desativado_retorna_none(self):
        agent = ImageAgent(cfg={"image_gen": {"enabled": False}}, state={})
        self.assertIsNone(agent.generate_image(text="teste", force=True))

    def test_coordenador_sobrevive_a_imagem_que_explode(self):
        self._stub_image_gen(fail=True)
        coord = MultiAgentCoordinator(
            client=FakeClient(), ai=FakeAI(),
            cfg={"image_gen": {"enabled": True, "prob": 1.0, "max_per_day": 5},
                 "dm": {"enabled": False}, "voice": {"enabled": False}},
            state={},
            agents=[ImageAgent(cfg={"image_gen": {"enabled": True, "prob": 1.0, "max_per_day": 5}}, state={}),
                    ContentAgent(ai=FakeAI(), cfg={}, state={})],
        )
        report = coord.run_all()
        self.assertTrue(report["content"]["ok"])
        self.assertIn("image", report)


class TestSelfHealingAgent(unittest.TestCase):
    def _breaker(self, state_name="open", opened_ago=10000, cooldown=5400):
        import time
        return {"state": state_name, "failures": 4, "fail_ts": [],
                "opened_ts": time.time() - opened_ago, "last_success_ts": 0.0,
                "failure_threshold": 4, "cooldown_sec": cooldown, "window_sec": 7200}

    def test_breaker_cooldown_vencido_e_resetado(self):
        state = {"cb_bsky": self._breaker("open", opened_ago=10000, cooldown=5400)}
        agent = SelfHealingAgent(cfg={}, state=state)
        res = agent.execute()
        self.assertEqual(state["cb_bsky"]["state"], "half_open")
        self.assertEqual(state["cb_bsky"]["failures"], 0)
        self.assertTrue(any("breaker" in f for f in res["correção_aplicada"]))
        self.assertFalse(res["precisa_de_humano"])

    def test_breaker_cooldown_ativo_nao_e_resetado(self):
        state = {"cb_bsky": self._breaker("open", opened_ago=60, cooldown=5400)}
        agent = SelfHealingAgent(cfg={}, state=state)
        res = agent.execute()
        self.assertEqual(state["cb_bsky"]["state"], "open")
        self.assertFalse(any("resetado" in f for f in res["correção_aplicada"]))

    def test_erro_desconhecido_nao_aplica_correcao_e_marca_humano(self):
        import time
        state = {"metrics": {"errors": [{"ts": time.time(), "sig": "coisa_estranha_xyz"}]}}
        agent = SelfHealingAgent(cfg={}, state=state)
        res = agent.execute()
        self.assertTrue(res["precisa_de_humano"])
        self.assertEqual(res["correção_aplicada"], [])

    def test_agente_nunca_explode(self):
        state = {"cb_bsky": "não-é-um-dict", "metrics": {"errors": "lixo"},
                 "blocked_until": 12345, "last_heartbeat": "data-invalida"}
        agent = SelfHealingAgent(cfg={}, state=state)
        res = agent.run()
        self.assertTrue(res["ok"])
        self.assertIn("erro_encontrado", res["result"])
        self.assertIn("correção_aplicada", res["result"])
        self.assertIn("precisa_de_humano", res["result"])

    def test_state_congelado_atualiza_heartbeat(self):
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(hours=10)).isoformat()
        state = {"last_heartbeat": old, "last_social_ts": old}
        agent = SelfHealingAgent(cfg={}, state=state)
        res = agent.execute()
        self.assertNotEqual(state["last_heartbeat"], old)
        self.assertTrue(any("congelado" in d for d in res["erro_encontrado"]))

    def test_blocked_until_expirado_e_limpo(self):
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(minutes=5)).isoformat()
        state = {"blocked_until": old}
        agent = SelfHealingAgent(cfg={}, state=state)
        agent.execute()
        self.assertEqual(state["blocked_until"], "")

    def test_bio_desatualizada_e_forcada(self):
        import datetime
        yesterday = (datetime.datetime.now(datetime.timezone.utc)
                     - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        client = FakeClient()
        state = {"bio_date": yesterday, "last_bio": ""}
        agent = SelfHealingAgent(client=client, ai=FakeAI(), cfg={}, state=state)
        res = agent.execute()
        self.assertEqual(client.updated_bio, "bio de teste")
        self.assertEqual(state["bio_date"], datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"))
        self.assertTrue(any("bio" in f for f in res["correção_aplicada"]))

    def test_login_falhando_e_revalidado(self):
        client = FakeClient()
        client.auth_error = True
        agent = SelfHealingAgent(client=client, ai=None, cfg={}, state={})
        res = agent.execute()
        self.assertEqual(client.login_calls, 1)
        self.assertFalse(client.auth_error)
        self.assertTrue(any("login" in f for f in res["correção_aplicada"]))

    def test_limite_de_correcoes_por_tick(self):
        import datetime
        old = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(hours=10)).isoformat()
        state = {"cb_bsky": self._breaker("open", opened_ago=10000, cooldown=5400),
                 "cb_ia": self._breaker("open", opened_ago=10000, cooldown=7200),
                 "last_heartbeat": old, "last_social_ts": old}
        cfg = {"agents": {"self_healing": {"max_fixes_per_tick": 1}}}
        agent = SelfHealingAgent(cfg=cfg, state=state)
        res = agent.execute()
        self.assertLessEqual(len(res["correção_aplicada"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

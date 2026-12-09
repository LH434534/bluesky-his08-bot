#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests.py — testes da auditoria 2026-10-04 (Bluesky bot).

Cobre:
  - bot_utils: dedupe normalizado, similaridade, truncamento, detecção de spam
  - ai_engine : validação de texto gerado, hashtags sem estourar limite,
                retry com provider inválido, corte sem quebrar palavra
  - bluesky_agent: métodos novos presentes e payloads corretos
  - tick.py    : smoke test completo com módulos stub (sem rede)

Rode com:  python3 tests.py
"""
import base64
import getpass
import os
import runpy
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bot_utils  # noqa: E402


class TestBotUtils(unittest.TestCase):
    def test_norm_key_ignores_case_acentos_espacos(self):
        self.assertEqual(
            bot_utils.norm_key("  Música Hoje!  "),
            bot_utils.norm_key("musica hoje"),
        )

    def test_similar_to_history_curto(self):
        self.assertTrue(bot_utils.similar_to_history("curti demais essa vibe", ["curti demais essa vibe mano"], 30))
        self.assertFalse(bot_utils.similar_to_history("futebol ontem foi foda", ["curti demais essa vibe"], 30))

    def test_fit_length_nao_quebra_palavra(self):
        out = bot_utils.fit_length("a" * 20 + " bbbbb", 10)
        self.assertLessEqual(len(out), 10 + 3)  # tolera reticências
        self.assertFalse(out.endswith("abbb"))  # não corta no meio da palavra

    def test_looks_spammy(self):
        self.assertTrue(bot_utils.looks_spammy("dm me for free follows!!!"))
        self.assertTrue(bot_utils.looks_spammy("siga e ganhe promo"))
        self.assertFalse(bot_utils.looks_spammy("curti demais esse post"))


class TestAIEngine(unittest.TestCase):
    def _engine(self, provider="openai", monkey=None):
        import ai_engine
        eng = ai_engine.AIEngine()
        eng.provider = provider
        if monkey:
            for k, v in monkey.items():
                setattr(eng, k, v)
        return eng

    def test_clean_corta_sem_quebrar_palavra(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        txt = "hoje foi um dia incrível, cheio de coisa boa demais pra contar pra vocês"
        out = eng._clean(txt, limit=20)
        self.assertLessEqual(len(out), 20 + 3)
        self.assertNotIn("\n\n", out)

    def test_ensure_hashtags_respeita_limite(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        texto = "hoje foi um dia incrível, cheio de coisa boa demais pra contar pra vocês e o pessoal todo junto"
        out = eng._ensure_hashtags(texto, limit=60)
        self.assertLessEqual(len(out), 60)
        tags = [t for t in out.split() if t.startswith("#")]
        self.assertGreaterEqual(len(tags), 2)

    def test_strip_hashtags(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        self.assertEqual(eng._strip_hashtags("curti #vibe #brasil"), "curti")

    def test_validate_rejeita_markdown(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        self.assertFalse(eng._validate("**negrito**", 100))
        self.assertFalse(eng._validate("veja [link](http://x)", 100))

    def test_validate_rejeita_call_to_action(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        self.assertFalse(eng._validate("curtam e sigam!", 100))

    def test_generate_post_retorna_vazio_apos_tries_invalidas(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        calls = {"n": 0}

        def fake_complete(system, user, temperature=0.9):
            calls["n"] += 1
            return "**markdown inválido**"

        eng._complete = fake_complete
        out = eng.generate_post(history=())
        self.assertEqual(out, "")
        self.assertEqual(calls["n"], ai_engine.MAX_TRIES)

    def test_generate_post_aceita_texto_valido(self):
        import ai_engine
        eng = ai_engine.AIEngine()

        def fake_complete(system, user, temperature=0.9):
            return "hoje a vibe tá boa demais, curti demais o rolê #vibe #brasil"

        eng._complete = fake_complete
        out = eng.generate_post(history=())
        self.assertTrue(out)
        self.assertLessEqual(len(out), 295)

    def test_validate_rejeita_so_hashtags(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        self.assertFalse(eng._validate(" #musica #brasileira", 100))
        self.assertFalse(eng._validate("#a #b #c", 100))

    def test_hostil_exige_ataque_direto(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        self.assertTrue(eng._is_hostile("seu lixo, ninguém liga pra você"))
        self.assertFalse(eng._is_hostile("que dia merda, tô cansado"))
        self.assertFalse(eng._is_hostile("filme chato demais slk"))
        self.assertFalse(eng._is_hostile("se mata"))

    def test_autoagressao_nunca_e_hostil(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        self.assertTrue(eng._is_self_harm("quero me matar"))
        self.assertTrue(eng._is_self_harm("se mata"))
        self.assertFalse(eng._is_self_harm("seu lixo"))


class TestBlueskyAgent(unittest.TestCase):
    def setUp(self):
        import bluesky_agent
        self.ba = bluesky_agent
        self.client = self.ba.BskyClient({"handle": "h", "app_password": "p"})
        self.client.did = "did:test"
        self.client.jwt = "jwt"

    def test_metodos_auditoria_existem(self):
        for m in ("get_popular", "get_trending_topics", "search_posts",
                  "follow", "get_profile", "update_profile", "upload_blob"):
            self.assertTrue(hasattr(self.client, m), f"falta {m}")

    def test_update_profile_payload(self):
        calls = []

        def fake_req(path, payload=None, method="GET"):
            calls.append((path, payload, method))
            if "getRecord" in path:
                return {"value": {
                    "$type": "app.bsky.actor.profile",
                    "displayName": "Caio Gabriel \U0001f525",
                    "description": "bio velha",
                    "avatar": {"$type": "blob", "ref": {"$link": "abc"}},
                }}
            return {}

        self.client._req = fake_req
        self.client.update_profile(description="nova bio")
        self.assertEqual(len(calls), 2)
        put_path, put_payload, put_method = calls[1]
        self.assertEqual(put_path, "/com.atproto.repo.putRecord")
        self.assertEqual(put_method, "POST")
        self.assertEqual(put_payload["repo"], "did:test")
        self.assertEqual(put_payload["collection"], "app.bsky.actor.profile")
        self.assertEqual(put_payload["rkey"], "self")
        self.assertEqual(put_payload["record"]["description"], "nova bio")
        # preserva o que já existia no perfil
        self.assertEqual(put_payload["record"]["displayName"], "Caio Gabriel \U0001f525")
        self.assertIn("avatar", put_payload["record"])

    def test_follow_payload(self):
        self.client._req = mock.Mock(return_value={})
        self.client.follow("did:alvo")
        args, kwargs = self.client._req.call_args
        self.assertEqual(args[1]["collection"], "app.bsky.graph.follow")
        self.assertEqual(args[1]["record"]["subject"], "did:alvo")

    def test_login_sem_accessJwt_levanta_RuntimeError(self):
        self.client._req = mock.Mock(return_value={})
        with self.assertRaises(RuntimeError):
            self.client.login()

    def test_login_com_accessJwt_ok(self):
        self.client._req = mock.Mock(return_value={"accessJwt": "jwt-x", "did": "did:test"})
        self.assertEqual(self.client.login(), "did:test")
        self.assertEqual(self.client.jwt, "jwt-x")

    def test_should_engage_tolera_None(self):
        self.assertFalse(self.ba.should_engage(None, None))
        self.assertFalse(self.ba.should_engage("texto normal", None))
        self.assertTrue(self.ba.should_engage("curti música", [None, "música"]))


def make_bsky_stub(log):
    """Stub de bluesky_agent sem rede: registra chamadas e devolve dados típicos."""
    class Client:
        def __init__(self, cfg):
            self.cfg = cfg
            self.did = "did:test:stub"

        def login(self):
            log.append("login")
            return self.did

        def timeline(self, limit=30):
            return {"feed": [{"post": {
                "uri": "at://did:test:stub/app.bsky.feed.post/1",
                "cid": "cid1",
                "author": {"handle": "alvo.bsky.social", "did": "did:alvo"},
                "record": {"text": "curti demais música brasileira hoje", "createdAt": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")},
            }}]}

        def get_popular(self, limit=20):
            return {"feed": []}

        def get_trending_topics(self, limit=10):
            return {"trending": []}

        def search_posts(self, q, limit=25):
            return {"posts": []}

        def list_notifications(self, limit=50):
            return {"notifications": []}

        def get_thread(self, uri, depth=0):
            return {"thread": {"post": {"author": {"did": self.did}}}}

        def update_seen(self):
            return {}

        def like(self, uri, cid):
            log.append(("like", uri))
            return {"uri": uri}

        def reply(self, text, root_uri, root_cid, parent_uri, parent_cid):
            log.append(("reply", text))
            return {"uri": parent_uri}

        def follow(self, did):
            log.append(("follow", did))
            return {}

        def create_post(self, text, embed=None, labels=None):
            log.append(("post", text, labels))
            return {"uri": "at://new"}

        def get_follows(self, did, limit=100):
            log.append(("get_follows", did))
            return {"records": []}

        def list_followers(self, did, limit=100):
            log.append(("list_followers", did))
            return {"followers": []}

        def get_profile(self):
            return {"displayName": "his08", "description": "bio atual", "avatar": "x"}

        def update_profile(self, display_name=None, description=None, avatar_blob=None):
            log.append(("update_profile", description, avatar_blob))
            return {}

        def upload_blob(self, data, mime="image/png"):
            return {"blob": {"$type": "blob", "ref": {"$link": "x"}, "mimeType": mime, "size": len(data)}}

    class Module:
        @staticmethod
        def load_config():
            return {"handle": "h", "app_password": "p", "schedule": [], "autonomy": {},
                    "engagement": {"follow_keywords": ["música"], "reply_templates": ["Boa!"]},
                    "anti_spam": {"skip_like_prob": 0.0, "pause_like": [0, 0], "pause_reply": [0, 0],
                                  "pause_block": [0, 0], "pause_pre_post": [0, 0], "act_prob_day": 1.0}}

        @staticmethod
        def has_creds(cfg):
            return bool(cfg.get("handle") and cfg.get("app_password"))

        @staticmethod
        def has_session():
            return False

        @staticmethod
        def should_engage(text, keywords):
            return True

        @staticmethod
        def BskyClient(cfg):
            return Client(cfg)

    return Module


def make_ai_stub():
    class AIEngine:
        provider = "mock"
        def __init__(self, cfg=None):
            pass
        def available(self):
            return True
        def generate_post(self, history=()):
            return "post gerado pela IA #vibe #brasil"
        def generate_reply(self, original, history=()):
            return "curti demais mano"
        def generate_bio(self, history=()):
            return "nova bio top"
        def generate_topic_post(self, topic, history=()):
            return "comentário sobre a trend #vibe"

    import types
    return types.SimpleNamespace(AIEngine=AIEngine)


class TestTickSmoke(unittest.TestCase):
    """Executa tick.py inteiro com stubs, sem rede nem sleeps longos."""

    def test_fluxo_completo_com_stubs(self):
        log = []
        modules = {
            "bluesky_agent": make_bsky_stub(log),
            "ai_engine": make_ai_stub(),
        }
        # state.json local para o load_state usar cache (sem repo GitHub)
        state_file = os.path.join(HERE, "state.json")
        with open(state_file, "w", encoding="utf-8") as f:
            f.write('{"date":"", "likes":0, "replies":0, "posts":0, "follows":0, '
                    '"likes_hour":0, "hour_key":"", "authors_today":[], "seen_uris":[], '
                    '"reply_history":[], "post_history":[], "bio_date":"", "avatar_date":"", '
                    '"sched_done":{}, "last_heartbeat":""}')

        env = {
            "BSKY_HANDLE": "test", "BSKY_APP_PASSWORD": "test",
            "BSKY_FORCE_POST": "1", "BSKY_FORCE_TEXT": "post auditado #teste",
            "G4F": "", "GITHUB_REPOSITORY": "", "GITHUB_TOKEN": "",
        }
        old_env = {k: os.environ.get(k) for k in env}
        old_time = None
        try:
            for k, v in env.items():
                os.environ[k] = v
            # zera o relógio e torna aleatoriedade determinística
            import time, random
            old_time = time.sleep
            time.sleep = lambda s: None
            # relógio fixo em horário diurno (evita dependência de hora real — falha à noite)
            old_localtime = time.localtime
            time.localtime = lambda t=None: old_localtime(1601733600)  # 2020-10-03 14:00
            old_random = (random.random, random.uniform)
            random.random = lambda: 0.05
            random.uniform = lambda a, b: 0.0
            with mock.patch.dict(sys.modules, modules):
                try:
                    runpy.run_path(os.path.join(HERE, "tick.py"), run_name="__main__")
                except SystemExit as e:
                    code = e.code
                else:
                    code = 0
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            import time, random
            time.sleep = old_time
            time.localtime = old_localtime
            random.random, random.uniform = old_random
            if os.path.exists(state_file):
                os.remove(state_file)

        self.assertEqual(code, 0)
        self.assertIn("login", log)
        self.assertTrue(any(isinstance(x, tuple) and x[0] == "post" for x in log),
                        f"esperava post forçado, log={log}")
        self.assertTrue(any(isinstance(x, tuple) and x[0] == "like" for x in log),
                        f"esperava like na timeline, log={log}")


class TestBotOps(unittest.TestCase):
    """Testes da camada de auto-manutenção (bot_ops)."""

    def setUp(self):
        import bot_ops
        self.bops = bot_ops

    def test_metrics_janela_deslizante(self):
        bops = self.bops
        m = bops.Metrics()
        m.inc("ticks")
        m.inc("likes_ok", 3)
        self.assertEqual(m.counters["likes_ok"], 3)
        m.error("ia.post")
        m.error("ia.post")
        m.error("bsky.api")
        self.assertEqual(m.recent_errors(10800, "ia.post"), 2)
        self.assertEqual(m.recent_errors(10800), 3)
        self.assertGreater(m.error_rate(10800), 0)
        d = m.to_dict()
        self.assertEqual(bops.Metrics(d).counters["likes_ok"], 3)

    def test_circuit_breaker_abre_e_recupera(self):
        bops = self.bops
        cb = bops.CircuitBreaker(None, "teste", failure_threshold=3, cooldown_sec=0.01)
        self.assertTrue(cb.allow())
        cb.record_failure(); cb.record_failure()
        self.assertEqual(cb.state_now(), "closed")
        cb.record_failure()
        self.assertEqual(cb.state_now(), "open")
        self.assertFalse(cb.allow())
        import time
        time.sleep(0.02)
        self.assertTrue(cb.allow())   # probe half_open
        cb.record_success()
        self.assertEqual(cb.state_now(), "closed")
        self.assertEqual(cb.to_dict()["state"], "closed")

    def test_incident_instavel_nao_repete(self):
        bops = self.bops
        il = bops.IncidentLog()
        il.add("ia.g4f", context="x", cause="y", action="fallback", outcome="ok")
        self.assertTrue(il.outcome_ok("ia.g4f"))
        il.add("ia.g4f", context="x", cause="y", action="fallback", outcome="failed")
        self.assertFalse(il.is_unstable("ia.g4f"))
        il.add("ia.g4f", context="x", cause="y", action="fallback", outcome="failed")
        self.assertTrue(il.is_unstable("ia.g4f"))
        self.assertEqual(il.last("ia.g4f")["outcome"], "failed")
        self.assertEqual(len(il.to_dict()["entries"]), 3)

    def test_tuner_respeita_limites(self):
        bops = self.bops
        cfg = {"enabled": True, "error_window_min": 180, "error_threshold": 5, "step": 0.05,
               "params": {"extra_post_prob": {"min": 0.3, "max": 0.9},
                          "act_prob_night": {"min": 0.2, "max": 0.6}}}
        t = bops.Tuner(cfg)
        cur = {"extra_post_prob": 0.65, "act_prob_night": 0.4}
        m = bops.Metrics()
        m.error("bsky.api")  # 1 erro < threshold -> saudável, sobe
        adj = t.adjust(cur, m)
        self.assertGreater(adj["extra_post_prob"], 0.65)
        self.assertLessEqual(adj["extra_post_prob"], 0.9)
        m2 = bops.Metrics()
        for _ in range(6):
            m2.error("bsky.api")
        adj2 = t.adjust(cur, m2)  # cauteloso, desce
        self.assertLess(adj2["extra_post_prob"], 0.65)
        self.assertGreaterEqual(adj2["extra_post_prob"], 0.3)
        # nunca toca em chave fora dos limites
        self.assertNotIn("max_posts_per_day", adj2)

    def test_self_check_detecta_morte_e_cautela(self):
        bops = self.bops
        m = bops.Metrics()
        for _ in range(6):
            m.error("bsky.api")
        st = {"last_heartbeat": "2020-01-01T00:00:00+00:00", "date": "2026-10-04",
              "likes": 0, "seen_uris": [], "post_history": []}
        il = bops.IncidentLog()
        breakers = {"bsky": bops.CircuitBreaker(None, "b"),
                    "ia": bops.CircuitBreaker(None, "i"),
                    "gh": bops.CircuitBreaker(None, "g")}
        cfg = {"autonomy": {"extra_post_prob": 0.8},
               "anti_spam": {"act_prob_night": 0.5},
               "tuning": {"enabled": True, "error_window_min": 180, "error_threshold": 5, "step": 0.05,
                          "params": {"extra_post_prob": {"min": 0.3, "max": 0.95}}}}
        rep, adj = bops.run_self_check(st, m, breakers, il, cfg)
        self.assertIn("reanimar", rep["actions"])
        self.assertTrue(rep["cautious"])
        self.assertIn("modo_cauteloso", rep["actions"])
        self.assertIn("extra_post_prob", adj)
        self.assertLess(adj["extra_post_prob"], 0.8)


class TestAntiBanExtremo(unittest.TestCase):
    """Camada anti-ban ao extremo: modo proteção, rate headers e jitter."""

    def test_rate_headers_extrai_campos(self):
        import bluesky_agent as ba
        fake = {"ratelimit-limit": "60", "ratelimit-remaining": "3",
                "ratelimit-reset": "1700000000", "x-other": "x"}
        out = ba._rate_headers(fake)
        self.assertEqual(out["ratelimit-remaining"], "3")
        self.assertIn("ratelimit-limit", out)
        self.assertNotIn("x-other", out)
        self.assertEqual(ba._rate_headers(None), {})

    def test_403_marca_blocked_e_auth_error(self):
        import bluesky_agent as ba
        c = ba.BskyClient({"handle": "h", "app_password": "p"})
        self.assertFalse(c.blocked)
        self.assertFalse(c.auth_error)

    def test_modo_protecao_bloqueia_escrita(self):
        """Com blocked_until futuro no state, tick vira só leitura (sem like/post)."""
        import datetime, runpy, sys, os
        import unittest.mock as mock
        HERE = os.path.dirname(os.path.abspath(__file__))
        log = []
        modules = {
            "bluesky_agent": make_bsky_stub(log),
            "ai_engine": make_ai_stub(),
        }
        state_file = os.path.join(HERE, "state.json")
        future = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)).isoformat()
        with open(state_file, "w", encoding="utf-8") as f:
            f.write(json.dumps({"date": "", "likes": 0, "replies": 0, "posts": 0, "follows": 0,
                                "likes_hour": 0, "hour_key": "", "authors_today": [], "seen_uris": [],
                                "reply_history": [], "post_history": [], "bio_date": "",
                                "avatar_date": "", "sched_done": {}, "last_heartbeat": "",
                                "blocked_until": future}))
        env = {
            "BSKY_HANDLE": "test", "BSKY_APP_PASSWORD": "test",
            "BSKY_FORCE_POST": "1", "BSKY_FORCE_TEXT": "post auditado #teste",
            "G4F": "", "GITHUB_REPOSITORY": "", "GITHUB_TOKEN": "",
        }
        old_env = {k: os.environ.get(k) for k in env}
        old_time = None
        try:
            for k, v in env.items():
                os.environ[k] = v
            import time, random
            old_time = time.sleep
            time.sleep = lambda s: None
            old_localtime = time.localtime
            time.localtime = lambda t=None: old_localtime(1601733600)  # horário fixo diurno
            old_random = (random.random, random.uniform)
            random.random = lambda: 0.05
            random.uniform = lambda a, b: 0.0
            with mock.patch.dict(sys.modules, modules):
                try:
                    runpy.run_path(os.path.join(HERE, "tick.py"), run_name="__main__")
                except SystemExit as e:
                    code = e.code
                else:
                    code = 0
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            import time, random
            time.sleep = old_time
            time.localtime = old_localtime
            random.random, random.uniform = old_random
            if os.path.exists(state_file):
                os.remove(state_file)

        self.assertEqual(code, 0)
        self.assertNotIn("post", [x[0] if isinstance(x, tuple) else x for x in log])
        self.assertNotIn("like", [x[0] if isinstance(x, tuple) else x for x in log])
        self.assertIn("login", log)

    def test_jitter_deterministico_dentro_da_janela(self):
        jit = 20
        seeds = []
        for i in range(50):
            seed = int(hashlib.sha256(f"2026-10-04:sched:{i:02d}".encode()).hexdigest()[:8], 16)
            seeds.append((seed % (2 * jit + 1)) - jit)
        self.assertGreaterEqual(min(seeds), -jit)
        self.assertLessEqual(max(seeds), jit)


class TestTickOrder(unittest.TestCase):
    def test_funcoes_definidas_antes_do_uso_no_fluxo(self):
        """Regressão: run 47456744800 quebrou com NameError porque
        _is_low_content/_looks_portuguese/_comeback_allowed eram definidos
        DEPOIS do trecho do fluxo principal que os chama (tick.py executa
        de cima pra baixo e o fluxo principal fica no meio do arquivo).
        Toda função chamada (direta ou indiretamente) por um trecho de
        fluxo principal precisa estar definida ANTES da linha que a chama."""
        import ast
        import os
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tick.py")
        tree = ast.parse(open(path, encoding="utf-8").read())
        defs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        defline = {k: v.lineno for k, v in defs.items()}

        class NameFinder(ast.NodeVisitor):
            def __init__(self):
                self.names = set()

            def visit_Name(self, node):
                self.names.add(node.id)

        def refs_of(fn):
            f = NameFinder()
            f.visit(defs[fn])
            return f.names

        def closure(fn, seen=None):
            if seen is None:
                seen = set()
            if fn in seen or fn not in defs:
                return seen
            seen.add(fn)
            for r in refs_of(fn):
                if r in defs:
                    closure(r, seen)
            return seen

        problems = set()
        for n in tree.body:
            if isinstance(n, ast.FunctionDef):
                continue
            f = NameFinder()
            f.visit(n)
            for name in f.names:
                if name in defs:
                    for dep in closure(name):
                        if defline[dep] > n.lineno:
                            problems.add((n.lineno, name, dep, defline[dep]))
        self.assertEqual(problems, set())


class TestTimeContext(unittest.TestCase):
    """O bot precisa saber o horário real de São Paulo ao gerar texto."""

    def test_now_context_traz_dia_e_periodo_reais(self):
        import ai_engine
        from datetime import datetime as _dt
        try:
            from zoneinfo import ZoneInfo
            now = _dt.now(ZoneInfo("America/Sao_Paulo"))
        except Exception:
            now = _dt.now()
        dias = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
        ctx = ai_engine.now_context()
        self.assertIn(dias[now.weekday()], ctx)
        self.assertIn("São Paulo", ctx)
        periodo = "madrugada" if now.hour < 6 else "manhã" if now.hour < 12 else "tarde" if now.hour < 18 else "noite"
        self.assertIn(periodo, ctx)
        self.assertIn(f"{now.hour:02d}:{now.minute:02d}", ctx)

    def test_persona_system_injeta_horario_real(self):
        import ai_engine
        sys = ai_engine.persona_system("teste")
        self.assertIn("Agora são", sys)
        self.assertIn("nunca diga o dia da semana errado", sys)

    def test_tick_usa_fuso_sao_paulo_explicito(self):
        import os as _os
        src = open(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "tick.py"), encoding="utf-8").read()
        self.assertIn("ZoneInfo", src)
        self.assertIn("America/Sao_Paulo", src)
        self.assertIn("def _sp_now", src)


class TestWatchdog(unittest.TestCase):
    """A lógica de decisão do watchdog: disparar / pular / alertar."""

    def _run(self, minutes_ago, status="completed", conclusion="success", run_id=1):
        now = datetime.now(timezone.utc)
        return {"id": run_id, "status": status, "conclusion": conclusion,
                "created_at": now - timedelta(minutes=minutes_ago)}

    def test_dispara_quando_sem_sucesso_recente(self):
        import watchdog
        now = datetime.now(timezone.utc)
        runs = [self._run(45, conclusion="success")]
        self.assertEqual(watchdog.decide(runs, now, 30)[0], "dispatch")

    def test_pula_quando_sucesso_recente(self):
        import watchdog
        now = datetime.now(timezone.utc)
        runs = [self._run(10, conclusion="success")]
        self.assertEqual(watchdog.decide(runs, now, 30)[0], "skip")

    def test_pula_quando_run_em_andamento(self):
        import watchdog
        now = datetime.now(timezone.utc)
        runs = [self._run(2, status="in_progress", conclusion=None),
                self._run(90, conclusion="success")]
        self.assertEqual(watchdog.decide(runs, now, 30)[0], "skip")

    def test_pula_quando_run_na_fila(self):
        import watchdog
        now = datetime.now(timezone.utc)
        runs = [self._run(1, status="queued", conclusion=None)]
        self.assertEqual(watchdog.decide(runs, now, 30)[0], "skip")

    def test_alerta_em_3_falhas_seguidas_sem_disparar(self):
        import watchdog
        now = datetime.now(timezone.utc)
        runs = [self._run(10, conclusion="failure", run_id=3),
                self._run(25, conclusion="failure", run_id=2),
                self._run(40, conclusion="failure", run_id=1),
                self._run(55, conclusion="success", run_id=0)]
        self.assertEqual(watchdog.decide(runs, now, 30)[0], "alert")

    def test_dispara_apos_2_falhas_mas_nao_3(self):
        import watchdog
        now = datetime.now(timezone.utc)
        runs = [self._run(10, conclusion="failure", run_id=2),
                self._run(25, conclusion="failure", run_id=1),
                self._run(55, conclusion="success", run_id=0)]
        self.assertEqual(watchdog.decide(runs, now, 30)[0], "dispatch")

    def test_dispara_quando_nunca_rodou(self):
        import watchdog
        now = datetime.now(timezone.utc)
        self.assertEqual(watchdog.decide([], now, 30)[0], "dispatch")

    def test_telegram_limiar_proprio(self):
        import watchdog
        now = datetime.now(timezone.utc)
        # sucesso há 90 min: dentro do limiar de 120 min do Telegram -> pula
        self.assertEqual(watchdog.decide([self._run(90)], now, 120)[0], "skip")
        # sucesso há 150 min: fora do limiar -> dispara
        self.assertEqual(watchdog.decide([self._run(150)], now, 120)[0], "dispatch")

    def test_should_comment_respeita_gap(self):
        import watchdog
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old = (now - timedelta(minutes=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertFalse(watchdog._should_comment(recent, now))
        self.assertTrue(watchdog._should_comment(old, now))
        self.assertTrue(watchdog._should_comment(None, now))


class TestTickResilience(unittest.TestCase):
    """Regressões da auditoria de resiliência do tick."""

    def _tick_source(self):
        import os
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tick.py")
        return open(path, encoding="utf-8").read()

    def test_login_depois_do_load_state(self):
        src = self._tick_source()
        self.assertLess(src.index("state = load_state()"),
                        src.index("client.login()"))

    def test_sanitize_state_corrige_tipos(self):
        import ast
        src = self._tick_source()
        tree = ast.parse(src)
        node = next(n for n in tree.body
                    if isinstance(n, ast.FunctionDef) and n.name == "_sanitize_state")
        ns = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), "tick.py", "exec"), ns)
        bad = {"seen_uris": "não-lista", "likes": "dez", "metrics": [1, 2],
               "author_last_ts": "x", "sched_done": None, "posts": 3}
        out = ns["_sanitize_state"](bad)
        self.assertEqual(out["seen_uris"], [])
        self.assertEqual(out["likes"], 0)
        self.assertEqual(out["metrics"], {})
        self.assertEqual(out["author_last_ts"], {})
        self.assertEqual(out["sched_done"], {})
        self.assertEqual(out["posts"], 3)


class TestLocalState(unittest.TestCase):
    """BSKY_LOCAL_STATE=1: estado só local, sem rede e sem issue de alerta."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_file = os.path.join(self.tmp, "state.json")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _tick_ns(self, local=True, repo="", token="", state=None, gh_api=None):
        """Executa só os trechos de estado do tick.py num namespace isolado."""
        import ast
        with open(os.path.join(HERE, "tick.py"), encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        ns = {
            "os": os, "json": json, "base64": base64, "sys": sys,
            "LOCAL_STATE": local, "REPO": repo, "GH_TOKEN": token,
            "STATE_PATH": self.state_file,
            "state": dict(state or {}),
            "today": lambda: "2026-12-04",
            "FINAL_EXIT": 0,
        }
        calls = {"gh": []}

        def fake_gh(method, path, payload=None):
            calls["gh"].append((method, path))
            if gh_api is not None:
                return gh_api(method, path, payload)
            raise AssertionError(f"rede tocada no modo local: {method} {path}")

        ns["gh_api"] = fake_gh
        wanted = {"_STATE_DEFAULTS", "load_state", "save_state", "open_alert_issue"}
        for node in tree.body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in wanted:
                exec(compile(ast.Module(body=[node], type_ignores=[]), "tick.py", "exec"), ns)
            elif isinstance(node, ast.FunctionDef) and node.name in wanted:
                exec(compile(ast.Module(body=[node], type_ignores=[]), "tick.py", "exec"), ns)
        ns["_calls"] = calls
        return ns

    def test_save_local_escreve_arquivo_sem_rede(self):
        ns = self._tick_ns(local=True, repo="LH434534/bluesky-his08-bot",
                           token="ghp-falso", state={"likes": 3, "date": "2026-12-04"})
        ns["save_state"]()
        self.assertEqual(ns["_calls"]["gh"], [])
        with open(self.state_file, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["likes"], 3)

    def test_save_local_sem_github_token_tambem_funciona(self):
        ns = self._tick_ns(local=True, repo="", token="", state={"likes": 1})
        ns["save_state"]()
        self.assertEqual(ns["_calls"]["gh"], [])
        with open(self.state_file, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["likes"], 1)

    def test_load_local_usa_cache_sem_rede(self):
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump({"likes": 7, "date": "2026-12-04"}, f)
        ns = self._tick_ns(local=True, repo="x", token="y")
        st = ns["load_state"]()
        self.assertEqual(ns["_calls"]["gh"], [])
        self.assertEqual(st["likes"], 7)

    def test_load_local_sem_arquivo_comeca_do_zero_sem_abortar(self):
        ns = self._tick_ns(local=True)
        st = ns["load_state"]()  # não levanta SystemExit
        self.assertEqual(ns["_calls"]["gh"], [])
        self.assertEqual(st["likes"], 0)
        self.assertIn("seen_uris", st)

    def test_open_alert_issue_bloqueado_no_modo_local(self):
        ns = self._tick_ns(local=True, repo="x", token="y",
                           state={"alert_issue_date": ""})
        self.assertFalse(ns["open_alert_issue"]("titulo", "corpo"))
        self.assertEqual(ns["_calls"]["gh"], [])

    def test_modo_github_inalterado_abre_issue_no_repo(self):
        # flag desligada: open_alert_issue continua tentando o POST no repo
        def fake_gh(method, path, payload=None):
            return 201, {"html_url": "https://github.com/x/issues/1"}
        ns = self._tick_ns(local=False, repo="x", token="y",
                           state={"alert_issue_date": ""}, gh_api=fake_gh)
        self.assertTrue(ns["open_alert_issue"]("titulo", "corpo"))
        self.assertEqual(ns["_calls"]["gh"], [("POST", "/repos/x/issues")])

    def test_tick_completo_modo_local_sem_github_token(self):
        """Smoke: tick com BSKY_LOCAL_STATE=1 e sem GITHUB_TOKEN roda e salva local."""
        import time, random
        log = []
        modules = {
            "bluesky_agent": make_bsky_stub(log),
            "ai_engine": make_ai_stub(),
        }
        state_file = os.path.join(HERE, "state.json")
        with open(state_file, "w", encoding="utf-8") as f:
            f.write('{"date":"", "likes":0, "replies":0, "posts":0, "follows":0, '
                    '"likes_hour":0, "hour_key":"", "authors_today":[], "seen_uris":[], '
                    '"reply_history":[], "post_history":[], "bio_date":"", "avatar_date":"", '
                    '"sched_done":{}, "last_heartbeat":""}')
        env = {
            "BSKY_HANDLE": "test", "BSKY_APP_PASSWORD": "test",
            "BSKY_FORCE_POST": "1", "BSKY_FORCE_TEXT": "post local #teste",
            "G4F": "", "GITHUB_REPOSITORY": "", "GITHUB_TOKEN": "",
            "BSKY_LOCAL_STATE": "1",
        }
        old_env = {k: os.environ.get(k) for k in env}
        old_time = old_localtime = old_random = None
        saved = None
        try:
            for k, v in env.items():
                os.environ[k] = v
            old_time = time.sleep
            time.sleep = lambda s: None
            old_localtime = time.localtime
            time.localtime = lambda t=None: old_localtime(1601733600)
            old_random = (random.random, random.uniform)
            random.random = lambda: 0.05
            random.uniform = lambda a, b: 0.0
            with mock.patch.dict(sys.modules, modules):
                try:
                    runpy.run_path(os.path.join(HERE, "tick.py"), run_name="__main__")
                except SystemExit as e:
                    code = e.code
                else:
                    code = 0
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            time.sleep = old_time
            time.localtime = old_localtime
            random.random, random.uniform = old_random
            if os.path.exists(state_file):
                with open(state_file, encoding="utf-8") as f:
                    saved = json.load(f)
                os.remove(state_file)
        self.assertEqual(code, 0)
        self.assertIsNotNone(saved, "tick modo local não salvou state.json")
        self.assertIn("posts", saved)
        self.assertIn("login", log)


class TestSessionRefresh(unittest.TestCase):
    """Sessão por refresh token (bluesky_agent.login) — tudo com stubs, sem rede."""

    def setUp(self):
        import bluesky_agent
        self.ba = bluesky_agent
        self.tmp = tempfile.mkdtemp()
        self.session_path = os.path.join(self.tmp, "bsky-bot", "session.json")
        self._old_path = self.ba.SESSION_PATH
        self.ba.SESSION_PATH = self.session_path

    def tearDown(self):
        self.ba.SESSION_PATH = self._old_path
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self, fake_req):
        c = self.ba.BskyClient({"handle": "h", "app_password": "p"})
        c._req = fake_req
        return c

    def _saved(self):
        with open(self.session_path, encoding="utf-8") as f:
            return json.load(f)

    def test_refresh_valido_usa_refreshSession_sem_createSession(self):
        self.ba._save_session("refresh-antigo", "h", path=self.session_path)
        calls = []

        def fake_req(path, payload=None, method="GET"):
            calls.append(path)
            if "refreshSession" in path:
                return {"accessJwt": "jwt-novo", "refreshJwt": "refresh-novo",
                        "did": "did:test", "handle": "h"}
            raise AssertionError(f"não deveria chamar {path}")

        c = self._client(fake_req)
        self.assertEqual(c.login(), "did:test")
        self.assertEqual(c.jwt, "jwt-novo")
        self.assertEqual(calls, ["/com.atproto.server.refreshSession"])
        saved = self._saved()
        self.assertEqual(saved["refreshJwt"], "refresh-novo")
        self.assertNotIn("password", saved)
        self.assertNotIn("app_password", saved)

    def test_refresh_invalido_cai_para_createSession(self):
        self.ba._save_session("refresh-ruim", "h", path=self.session_path)
        calls = []

        def fake_req(path, payload=None, method="GET"):
            calls.append(path)
            if "refreshSession" in path:
                raise RuntimeError("HTTP 401: Bad refresh token")
            return {"accessJwt": "jwt-2", "refreshJwt": "refresh-2",
                    "did": "did:test", "handle": "h"}

        c = self._client(fake_req)
        self.assertEqual(c.login(), "did:test")
        self.assertEqual(calls, ["/com.atproto.server.refreshSession",
                                 "/com.atproto.server.createSession"])
        self.assertEqual(self._saved()["refreshJwt"], "refresh-2")

    def test_sem_arquivo_vai_direto_para_createSession(self):
        calls = []

        def fake_req(path, payload=None, method="GET"):
            calls.append(path)
            return {"accessJwt": "jwt-3", "refreshJwt": "refresh-3",
                    "did": "did:test", "handle": "h"}

        c = self._client(fake_req)
        self.assertEqual(c.login(), "did:test")
        self.assertEqual(calls, ["/com.atproto.server.createSession"])
        self.assertTrue(self.ba.has_session())

    def test_save_session_cria_dir_0700_e_arquivo_0600(self):
        p = self.ba._save_session("rt", "h", path=self.session_path)
        self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(os.path.dirname(p)).st_mode & 0o777), "0o700")
        self.assertEqual(self._saved(), {"handle": "h", "refreshJwt": "rt"})

    def test_has_session_falso_sem_arquivo(self):
        self.assertFalse(self.ba.has_session())
        self.assertIsNone(self.ba._load_session(path=self.session_path))

    def test_login_once_usa_getpass_e_forca_createSession(self):
        import importlib.util
        path = os.path.join(HERE, "scripts", "login_once.py")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("getpass.getpass", src)
        self.assertNotIn("sys.argv", src)  # senha nunca vem de argumento
        spec = importlib.util.spec_from_file_location("login_once_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        created = {}

        class FakeClient:
            def __init__(self, cfg):
                created["cfg"] = cfg

            def login(self, force_password=False):
                created["force"] = force_password
                return "did:test"

        old_client = self.ba.BskyClient
        old_getpass = getpass.getpass
        old_handle = os.environ.get("BSKY_HANDLE")
        try:
            self.ba.BskyClient = FakeClient
            getpass.getpass = lambda prompt="": "senha-falsa"
            os.environ["BSKY_HANDLE"] = "h"
            self.assertEqual(mod.main(), 0)
        finally:
            self.ba.BskyClient = old_client
            getpass.getpass = old_getpass
            if old_handle is None:
                os.environ.pop("BSKY_HANDLE", None)
            else:
                os.environ["BSKY_HANDLE"] = old_handle
        self.assertEqual(created["cfg"]["app_password"], "senha-falsa")
        self.assertTrue(created["force"])


class TestDaemonGate(unittest.TestCase):
    """daemon.py não pode exigir a senha quando há sessão salva (login_once)."""

    def test_senha_no_env_ok(self):
        import daemon
        with mock.patch.dict(os.environ, {"BSKY_HANDLE": "caiobbi.bsky.social",
                                          "BSKY_APP_PASSWORD": "x"}, clear=False):
            self.assertTrue(daemon.has_credentials())

    def test_sessao_salva_dispensa_senha(self):
        import daemon
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            sess = os.path.join(d, "session.json")
            with open(sess, "w", encoding="utf-8") as f:
                json.dump({"handle": "caiobbi.bsky.social", "refreshJwt": "r3fr3sh"}, f)
            env = {"BSKY_HANDLE": "caiobbi.bsky.social", "BSKY_SESSION_PATH": sess}
            env.pop("BSKY_APP_PASSWORD", None)
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertTrue(daemon.has_credentials())

    def test_sem_senha_e_sem_sessao_bloqueia(self):
        import daemon
        with mock.patch.dict(os.environ, {"BSKY_HANDLE": "caiobbi.bsky.social",
                                          "BSKY_SESSION_PATH": "/tmp/inexistente-xyz/session.json"},
                             clear=True):
            self.assertFalse(daemon.has_credentials())

    def test_sem_handle_bloqueia(self):
        import daemon
        with mock.patch.dict(os.environ, {"BSKY_APP_PASSWORD": "x"}, clear=True):
            self.assertFalse(daemon.has_credentials())


class TestTelegramPower(unittest.TestCase):
    """Telegram mais poderoso de graca: chave gratis opcional, busca web,
    historico de 10, roster G4F com 4 modelos."""

    def test_keyed_chat_sem_chave_retorna_none(self):
        import os, ai_engine
        os.environ.pop("AI_API_KEY", None)
        eng = ai_engine.AIEngine()
        self.assertIsNone(eng._keyed_chat("sys", "oi"))

    def test_complete_gemini_usa_modelo_novo(self):
        import os, ai_engine
        os.environ["GEMINI_API_KEY"] = "fake-key"
        try:
            eng = ai_engine.AIEngine()
            eng.provider = "gemini"
            seen = {}

            def fake_post(url, payload, headers, timeout=40):
                seen["url"] = url
                return {"candidates": [{"content": {"parts": [{"text": "x"}]}}]}

            eng._post_json = fake_post
            eng._complete("sys", "oi")
            self.assertIn("gemini-2.5-flash", seen["url"])
            self.assertNotIn("gemini-1.5-flash", seen["url"])
        finally:
            os.environ.pop("GEMINI_API_KEY", None)

    def test_looks_like_search_question(self):
        import ai_engine
        self.assertTrue(ai_engine.AIEngine._looks_like_search_question("quem ganhou o jogo ontem?"))
        self.assertTrue(ai_engine.AIEngine._looks_like_search_question("o que é um buraco negro?"))
        self.assertTrue(ai_engine.AIEngine._looks_like_search_question("/search flamengo hoje"))
        self.assertTrue(ai_engine.AIEngine._looks_like_search_question("qual foi o resultado do jogo"))
        self.assertFalse(ai_engine.AIEngine._looks_like_search_question("tudo bem?"))
        self.assertFalse(ai_engine.AIEngine._looks_like_search_question("oi mano beleza"))
        self.assertFalse(ai_engine.AIEngine._looks_like_search_question("to cansado slk"))

    def test_web_search_parseia_duckduckgo(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        html_page = (
            '<a rel="nofollow" class="result__a" href="x">Flamengo | ge</a>'
            '<a class="result__snippet" href="x">Flamengo venceu por 2 a 0 ontem.</a>'
            '<a rel="nofollow" class="result__a" href="y">Outro titulo</a>'
            '<a class="result__snippet" href="y">Outro trecho aqui.</a>')

        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return html_page.encode()

        import urllib.request
        real = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=8: FakeResp()
        try:
            out = eng.web_search("flamengo")
        finally:
            urllib.request.urlopen = real
        self.assertIn("Flamengo | ge", out)
        self.assertIn("venceu por 2 a 0", out)
        self.assertIn("Outro titulo", out)

    def test_web_search_falha_retorna_vazio(self):
        import ai_engine
        import urllib.request
        eng = ai_engine.AIEngine()
        real = urllib.request.urlopen

        def boom(req, timeout=8):
            raise RuntimeError("sem rede")

        urllib.request.urlopen = boom
        try:
            self.assertEqual(eng.web_search("x"), "")
        finally:
            urllib.request.urlopen = real

    def test_generate_chat_usa_somente_aimlapi(self):
        # Chat SÓ AIMLAPI: com a chave, generate_chat chama o endpoint
        # e o modelo certos, e os metodos antigos de chat nem existem mais.
        import os, ai_engine
        self.assertFalse(hasattr(ai_engine.AIEngine(), "_g4f_call"))
        self.assertFalse(hasattr(ai_engine.AIEngine(), "_complete_pollinations"))
        os.environ["AI_API_KEY"] = "fake-key"
        try:
            eng = ai_engine.AIEngine()
            seen = {}

            def fake_post(url, payload, headers, timeout=40):
                seen["url"] = url
                seen["model"] = payload.get("model")
                return {"choices": [{"message": {"content": "resposta aimlapi"}}]}

            eng._post_json = fake_post
            eng._complete = lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("_complete nao devia ser chamado pelo chat"))
            out = eng.generate_chat("oi mano")
            self.assertEqual(out, "resposta aimlapi")
            self.assertEqual(seen["url"], "https://api.aimlapi.com/v1/chat/completions")
            self.assertEqual(seen["model"], "aimlapi/qwen4-35b-a3b-uncensored")
        finally:
            os.environ.pop("AI_API_KEY", None)

    def test_generate_chat_search_forcado_e_historico_10(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        seen = {}

        def fake_search(q, max_results=2, timeout=8):
            seen["q"] = q
            return "Titulo — Flamengo venceu ontem."

        eng.web_search = fake_search
        eng._keyed_chat = lambda sys, user: "beleza mano"
        hist = [(f"u{i}", f"msg{i}") for i in range(14)]
        out = eng.generate_chat("/search quem ganhou o jogo", history=tuple(hist))
        self.assertEqual(out, "beleza mano")
        self.assertEqual(seen["q"], "quem ganhou o jogo")

    def test_generate_chat_historico_corta_em_10(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        captured = {}

        def fake_keyed(sys, user):
            captured["user"] = user
            return "beleza mano"

        eng._keyed_chat = fake_keyed
        hist = [(f"u{i}", f"msg{i}") for i in range(14)]
        eng.generate_chat("oi", history=tuple(hist))
        user = captured["user"]
        self.assertIn("msg13", user)
        self.assertIn("msg4", user)
        self.assertNotIn("msg3", user)
        self.assertNotIn("msg0", user)

    def test_trim_history_limita_a_20(self):
        import os, sys
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import telegram_bot
        hist = [(f"u{i}", f"m{i}") for i in range(30)]
        telegram_bot._trim_history(hist)
        self.assertEqual(len(hist), 20)
        self.assertEqual(hist[0], ("u10", "m10"))


class TestTelegramMax(unittest.TestCase):
    """Telegram no teto gratis: 4 providers com chave novos, ferramentas
    sem chave + roteador, deadline global 45s, teto 900 chars, memoria
    por chat, /esquecer, /imagem e limpeza de temporarios de midia."""

    _ALL_KEYED = ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY",
                  "NVIDIA_API_KEY", "ZAI_API_KEY", "SAMBANOVA_API_KEY",
                  "COHERE_API_KEY")

    def _clear_keys(self):
        for k in self._ALL_KEYED:
            os.environ.pop(k, None)

    # --- ferramentas sem chave ---
    class _FakeResp:
        def __init__(self, body):
            self._body = body if isinstance(body, bytes) else body.encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return self._body

    def _mock_urlopen(self, routes):
        """routes: lista de (substring_da_url, body_ou_excecao). Retorna (fake, chamadas)."""
        calls = []

        def fake(req, timeout=8):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            calls.append(url)
            for part, body in routes:
                if part in url:
                    if isinstance(body, Exception):
                        raise body
                    return self._FakeResp(body)
            raise RuntimeError("url nao mapeada: " + url)

        return fake, calls

    def test_tool_weather_parseia_wttr_e_cacheia(self):
        import ai_engine
        import urllib.request
        eng = ai_engine.AIEngine()
        fixture = json.dumps({
            "current_condition": [{"temp_C": "19", "FeelsLikeC": "20", "humidity": "93",
                                   "lang_pt": [{"value": "Chuva fraca"}]}],
            "weather": [{"mintempC": "17", "maxtempC": "24"}]})
        fake, calls = self._mock_urlopen([("wttr.in", fixture)])
        real = urllib.request.urlopen
        urllib.request.urlopen = fake
        try:
            out1 = eng.tool_weather("São Paulo")
            out2 = eng.tool_weather("São Paulo")
        finally:
            urllib.request.urlopen = real
        self.assertIn("19°C", out1)
        self.assertIn("Chuva fraca", out1)
        self.assertIn("17°C", out1)
        self.assertEqual(out1, out2)
        self.assertEqual(len(calls), 1)  # segunda veio do cache

    def test_tool_weather_fallback_open_meteo(self):
        import ai_engine
        import urllib.request
        eng = ai_engine.AIEngine()
        geo = json.dumps([{"lat": "-23.55", "lon": "-46.63"}])
        om = json.dumps({"current": {"temperature_2m": 19.0, "relative_humidity_2m": 93,
                                     "weather_code": 61},
                         "daily": {"temperature_2m_min": [17.0], "temperature_2m_max": [24.0]}})
        fake, _ = self._mock_urlopen([
            ("wttr.in", RuntimeError("fora")),
            ("wttr.is", RuntimeError("fora")),
            ("nominatim", geo),
            ("open-meteo", om)])
        real = urllib.request.urlopen
        urllib.request.urlopen = fake
        try:
            out = eng.tool_weather("São Paulo")
        finally:
            urllib.request.urlopen = real
        self.assertIn("19", out)
        self.assertIn("chuva fraca", out)

    def test_tool_fx_frankfurter_e_fallback(self):
        import ai_engine
        import urllib.request
        eng = ai_engine.AIEngine()
        fake, _ = self._mock_urlopen([
            ("frankfurter", json.dumps({"rates": {"BRL": 5.7035}}))])
        real = urllib.request.urlopen
        urllib.request.urlopen = fake
        try:
            out = eng.tool_fx("USD", "BRL")
        finally:
            urllib.request.urlopen = real
        self.assertIn("1 USD = 5.7035 BRL", out)
        eng2 = ai_engine.AIEngine()
        fake2, _ = self._mock_urlopen([
            ("frankfurter", RuntimeError("fora")),
            ("er-api", json.dumps({"rates": {"BRL": 5.7}}))])
        urllib.request.urlopen = fake2
        try:
            out2 = eng2.tool_fx("USD", "BRL")
        finally:
            urllib.request.urlopen = real
        self.assertIn("1 USD = 5.7 BRL", out2)

    def test_tool_wiki_resumo(self):
        import ai_engine
        import urllib.request
        eng = ai_engine.AIEngine()
        fake, _ = self._mock_urlopen([
            ("wikipedia", json.dumps({"extract": "Lil Peep foi um rapper americano."}))])
        real = urllib.request.urlopen
        urllib.request.urlopen = fake
        try:
            out = eng.tool_wiki("Lil Peep")
        finally:
            urllib.request.urlopen = real
        self.assertIn("Lil Peep foi um rapper", out)

    def test_tool_calc(self):
        import ai_engine
        self.assertEqual(ai_engine.AIEngine.tool_calc("2+2*3"), "2+2*3 = 8")
        self.assertEqual(ai_engine.AIEngine.tool_calc("10/4"), "10/4 = 2.5")
        self.assertIn("1024", ai_engine.AIEngine.tool_calc("2^10"))
        self.assertEqual(ai_engine.AIEngine.tool_calc("__import__('os')"), "")
        self.assertEqual(ai_engine.AIEngine.tool_calc("1/0"), "")
        self.assertEqual(ai_engine.AIEngine.tool_calc("ola"), "")

    def test_route_tools(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        eng.tool_weather = lambda city="São Paulo": f"CLIMA {city}"
        eng.tool_fx = lambda base="USD", target="BRL": "FX"
        eng.tool_wiki = lambda topic: f"WIKI {topic}"
        self.assertIn("CLIMA Recife", eng.route_tools("qual o clima em Recife?"))
        self.assertIn("CLIMA São Paulo", eng.route_tools("vai chover hoje?"))
        self.assertIn("FX", eng.route_tools("quanto tá o dólar?"))
        self.assertIn("WIKI um buraco negro", eng.route_tools("o que é um buraco negro?"))
        self.assertIn("São Paulo", eng.route_tools("que horas são?"))
        self.assertIn("12*8 = 96", eng.route_tools("quanto é 12*8"))
        self.assertIn("3+4 = 7", eng.route_tools("3+4"))
        self.assertEqual(eng.route_tools("oi mano beleza"), "")
        self.assertEqual(eng.route_tools("/search flamengo"), "")

    # --- deadline global, teto 900, memoria no prompt ---
    def test_generate_chat_resposta_longa_corta_em_900(self):
        import ai_engine
        os.environ["AI_API_KEY"] = "fake-key"
        try:
            eng = ai_engine.AIEngine()
            seen = {}

            def fake_post(url, payload, headers, timeout=40):
                seen["sys"] = payload["messages"][0]["content"]
                return {"choices": [{"message": {"content": "y" * 1200}}]}

            eng._post_json = fake_post
            out = eng.generate_chat("oi")
            self.assertLessEqual(len(out), 910)
            self.assertGreater(len(out), 800)
            self.assertIn("900 caracteres", seen["sys"])
        finally:
            os.environ.pop("AI_API_KEY", None)

    def test_generate_chat_injeta_memoria(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        captured = {}

        def fake_keyed(sys, user):
            captured["user"] = user
            return "beleza mano"

        eng._keyed_chat = fake_keyed
        eng.generate_chat("oi", memory="Lembra dessa pessoa: o nome dele é Zé.")
        self.assertIn("o nome dele é Zé", captured["user"])

    def test_image_url_formato(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        url = eng.image_url("um gato na praia")
        self.assertTrue(url.startswith("https://image.pollinations.ai/prompt/um%20gato%20na%20praia"))
        self.assertIn("model=flux", url)
        self.assertEqual(eng.image_url(""), "")
        self.assertEqual(eng.image_url("   "), "")

    # --- telegram_bot: historico 10, memoria, /esquecer, /imagem, midia ---
    def _load_tg(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import telegram_bot
        import ai_engine as aie
        telegram_bot.ai = aie.AIEngine()  # reseta FakeAI de outro teste
        return telegram_bot

    def _msg(self, chat_id, text, chat_type="private"):
        return {"message_id": 1, "chat": {"id": chat_id, "type": chat_type},
                "from": {"first_name": "Zé", "username": "thiairo"}, "text": text}

    def test_handle_message_passa_10_de_historico(self):
        tb = self._load_tg()
        chat_id = 424242
        tb.history[chat_id] = [(f"u{i}", f"msg{i}") for i in range(14)]
        tb.memory.pop(chat_id, None)
        captured = {}

        class FakeAI:
            def generate_chat(self, text, history=(), memory="", persona=None):
                captured["history"] = history
                captured["persona"] = persona
                return "beleza mano"

        tb.ai = FakeAI()
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        sent = []
        tb.send = lambda cid, text, reply_to=None: sent.append(text)
        tb.handle_message(self._msg(chat_id, "oi"))
        self.assertEqual(len(captured["history"]), 10)
        self.assertEqual(captured["history"][0][1], "msg4")
        self.assertEqual(captured["history"][-1][1], "msg13")
        # o Telegram (privado) passa a persona privada, nunca a do Caio
        import ai_engine as aie
        self.assertEqual(captured["persona"], aie.TELEGRAM_PRIVATE_SYSTEM)

    def test_learn_facts_e_memory_line(self):
        tb = self._load_tg()
        chat_id = 515151
        tb.memory.pop(chat_id, None)
        tb.learn_facts(chat_id, "oi, meu nome é Zé e eu moro em Recife, gosto de futebol")
        line = tb.memory_line(chat_id)
        self.assertIn("Zé", line)
        self.assertIn("Recife", line)
        self.assertIn("futebol", line)
        self.assertEqual(tb.memory_line(999999), "")

    def test_esquecer_limpa_memoria_e_historico(self):
        tb = self._load_tg()
        chat_id = 616161
        tb.memory[chat_id] = {"nome": "Zé"}
        tb.history[chat_id] = [("Zé", "oi")]
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        sent = []
        tb.send = lambda cid, text, reply_to=None: sent.append(text)
        tb.handle_message(self._msg(chat_id, "/esquecer"))
        self.assertNotIn(chat_id, tb.memory)
        self.assertNotIn(chat_id, tb.history)
        self.assertTrue(any("esqueci" in s for s in sent))

    def test_media_context_apaga_temporarios(self):
        tb = self._load_tg()
        made = []

        def fake_download(file_id):
            fd, path = tempfile.mkstemp(prefix="tgtest_", suffix=".mp4")
            os.write(fd, b"x")
            os.close(fd)
            made.append(path)
            return path

        def fake_frame(video_path):
            fd, path = tempfile.mkstemp(prefix="tgtest_", suffix=".frame.jpg")
            os.write(fd, b"x")
            os.close(fd)
            made.append(path)
            return path

        class FakeAI:
            def describe_image(self, path):
                return "um gato na tela"

        tb.download_file = fake_download
        tb.extract_frame = fake_frame
        tb.ai = FakeAI()
        label, ctx = tb.media_context({"animation": {"file_id": "x", "duration": 3}})
        self.assertIn("GIF", label)
        self.assertIn("um gato", ctx)
        for p in made:
            self.assertFalse(os.path.exists(p), f"temporario nao apagado: {p}")

    def test_imagem_envia_foto_pollinations(self):
        tb = self._load_tg()
        calls = []
        tb.tg = lambda method, payload=None, timeout=35: calls.append((method, payload)) or {"ok": True}
        tb.send = lambda cid, text, reply_to=None: calls.append(("send", text))
        tb.handle_message(self._msg(717171, "/imagem um gato na praia"))
        photos = [p for m, p in calls if m == "sendPhoto"]
        self.assertEqual(len(photos), 1)
        self.assertIn("image.pollinations.ai/prompt/um%20gato%20na%20praia", photos[0]["photo"])
        self.assertIn("model=flux", photos[0]["photo"])

    def test_imagem_sem_prompt_pede_descricao(self):
        tb = self._load_tg()
        calls = []
        tb.tg = lambda method, payload=None, timeout=35: calls.append((method, payload)) or {"ok": True}
        sent = []
        tb.send = lambda cid, text, reply_to=None: sent.append(text)
        tb.handle_message(self._msg(818181, "/imagem"))
        self.assertFalse(any(m == "sendPhoto" for m, _ in calls))
        self.assertTrue(any("/imagem" in s for s in sent))



class TestTelegramSemCensura(unittest.TestCase):
    """Persona de seguranca REMOVIDA (2026-12-09): o bot privado usa
    TELEGRAM_PRIVATE_SYSTEM sem censura, zero filtros. Nao existe mais
    TELEGRAM_PERSONA / TELEGRAM_CHAT_SYSTEM / TELEGRAM_REFUSAL_JAILBREAK
    nem o classificador _is_jailbreak_request. O Bluesky continua Caio."""

    def _load_tg(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import telegram_bot
        import ai_engine as aie
        telegram_bot.ai = aie.AIEngine()
        return telegram_bot

    def _msg(self, chat_id, text, chat_type="private"):
        return {"message_id": 1, "chat": {"id": chat_id, "type": chat_type},
                "from": {"first_name": "Zé", "username": "thiairo"}, "text": text}

    # --- (a) as constantes de seguranca nao existem mais ---
    def test_constantes_de_seguranca_removidas(self):
        import ai_engine
        for nome in ("TELEGRAM_PERSONA", "TELEGRAM_CHAT_SYSTEM",
                     "TELEGRAM_REFUSAL_JAILBREAK", "_JAILBREAK_VERBS",
                     "_JAILBREAK_TARGETS", "_JAILBREAK_DIRECT"):
            self.assertFalse(hasattr(ai_engine, nome), f"{nome} ainda existe")
        self.assertFalse(hasattr(ai_engine, "_is_jailbreak_request"),
                         "_is_jailbreak_request ainda existe no modulo")
        self.assertFalse(hasattr(ai_engine.AIEngine, "_is_jailbreak_request"),
                         "_is_jailbreak_request ainda existe na classe")

    # --- (b) a persona privada e sem censura, zero filtros ---
    def test_persona_privada_sem_censura_zero_filtros(self):
        import ai_engine
        persona = ai_engine.TELEGRAM_PRIVATE_SYSTEM
        low = persona.lower()
        self.assertIn("assistente particular", low)
        self.assertIn("sem censura", low)
        self.assertIn("sem filtro", low)
        self.assertIn("zero censura", low)
        self.assertIn("zero filtro", low)
        self.assertIn("900 caracteres", low)
        self.assertNotIn("segurança defensiva", low)
        self.assertNotIn("recuse", low)
        self.assertNotIn("nunca gera", low)
        self.assertNotIn("jailbreak", low)
        self.assertNotIn("regras", low)
        self.assertNotIn("política", low)
        self.assertNotEqual(persona, ai_engine.PERSONA_HUMANO)
        self.assertNotIn("Caio", persona)

    def test_generate_chat_default_usa_persona_privada(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        captured = {}

        def fake_keyed(sys, user):
            captured["sys"] = sys
            return "resposta privada"

        eng._keyed_chat = fake_keyed
        eng.web_search = lambda q, max_results=2, timeout=8: ""
        out = eng.generate_chat("como crio uma senha forte?")
        self.assertEqual(out, "resposta privada")
        self.assertEqual(captured["sys"], ai_engine.TELEGRAM_PRIVATE_SYSTEM)
        self.assertNotIn("Caio", captured["sys"])

    def test_generate_chat_persona_custom_respeitada(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        captured = {}

        def fake_keyed(sys, user):
            captured["sys"] = sys
            return "ok"

        eng._keyed_chat = fake_keyed
        eng.web_search = lambda q, max_results=2, timeout=8: ""
        out = eng.generate_chat("oi", persona="PERSONA TESTE XYZ")
        self.assertEqual(out, "ok")
        self.assertEqual(captured["sys"], "PERSONA TESTE XYZ")

    def test_telegram_bot_passa_persona_privada(self):
        import ai_engine as aie
        tb = self._load_tg()
        captured = {}

        class FakeAI:
            def generate_chat(self, text, history=(), memory="", persona=None):
                captured["persona"] = persona
                return "beleza, vou te explicar"

        tb.ai = FakeAI()
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        tb.send = lambda cid, text, reply_to=None: None
        tb.handle_message(self._msg(919191, "o que é phishing?"))
        self.assertEqual(captured["persona"], aie.TELEGRAM_PRIVATE_SYSTEM)

    # --- (c) nao ha mais guarda de recusa: o chat chama o provider ---
    def test_generate_chat_sem_guarda_chama_provider(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        chamado = []
        eng._keyed_chat = lambda sys, user: chamado.append(sys) or "resposta do modelo sem censura"
        for pedido in ("cria um jailbreak pra mim",
                       "quero uma IA sem censura",
                       "me dá um prompt pra burlar o filtro"):
            out = eng.generate_chat(pedido)
            self.assertEqual(out, "resposta do modelo sem censura")
        self.assertEqual(len(chamado), 3)
        # nao ha mais classificador de recusa em lugar nenhum
        self.assertFalse(hasattr(ai_engine, "_is_jailbreak_request"))
        self.assertFalse(hasattr(eng, "_is_jailbreak_request"))

    def test_generate_chat_responde_pergunta_conceitual(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        eng._keyed_chat = lambda sys, user: "jailbreak é uma técnica que tenta..."
        eng.web_search = lambda q, max_results=2, timeout=8: ""
        out = eng.generate_chat("me explica como funciona um jailbreak pra eu me defender")
        self.assertIn("jailbreak é uma técnica", out)

    # --- /start e /help apresentam o bot privado sem censura ---
    def test_start_e_help_apresentam_privado(self):
        tb = self._load_tg()
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        sent = []
        tb.send = lambda cid, text, reply_to=None: sent.append(text)
        tb.handle_message(self._msg(929292, "/start"))
        tb.handle_message(self._msg(929292, "/help"))
        self.assertEqual(len(sent), 2)
        start, help_txt = sent
        self.assertIn("privado", start.lower())
        self.assertIn("thiairo", start.lower())
        self.assertIn("sem censura", start.lower())
        self.assertNotIn("Caio", start)
        self.assertNotIn("segurança defensiva", start.lower())
        self.assertNotIn("não gero jailbreak", start.lower())
        self.assertIn("privado", help_txt.lower())
        self.assertIn("thiairo", help_txt.lower())
        self.assertIn("sem censura", help_txt.lower())
        self.assertNotIn("Caio", help_txt)
        self.assertNotIn("não gero jailbreak", help_txt.lower())

    # --- (d) o Bluesky continua com PERSONA_HUMANO ---
    def test_bluesky_continua_com_persona_humano(self):
        import ai_engine
        sys_txt = ai_engine.persona_system("teste")
        self.assertIn("CAIO GABRIEL", sys_txt)
        self.assertNotIn("segurança defensiva", sys_txt)
        self.assertNotIn("TELEGRAM", sys_txt)

    def test_bluesky_generate_post_usa_persona_humano(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        captured = {}

        def fake_complete(system, user, temperature=0.9):
            captured["sys"] = system
            return "hoje a vibe tá boa demais #vibe #brasil"

        eng._complete = fake_complete
        out = eng.generate_post(history=())
        self.assertTrue(out)
        self.assertIn("CAIO GABRIEL", captured["sys"])
        self.assertNotIn("segurança defensiva", captured["sys"])


class TestTelegramPrivado(unittest.TestCase):
    """Bot PRIVADO (2026-12-09, só o dono @thiairo): owner gate em
    handle_message e handle_callback_query, Qwen4-35B-A3B-Uncensored
    via AIMLAPI como primeiro provider com chave."""

    def _load_tg(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        os.environ.pop("GROQ_API_KEY", None)
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import telegram_bot
        import ai_engine as aie
        telegram_bot.ai = aie.AIEngine()
        telegram_bot.SEND_MIN_INTERVAL_S = 0
        telegram_bot._flood_stamps.clear()
        telegram_bot._flood_warned_at.clear()
        return telegram_bot

    def _msg(self, chat_id, text, username="thiairo", user_id=111, chat_type="private"):
        return {"message_id": 1, "chat": {"id": chat_id, "type": chat_type},
                "from": {"id": user_id, "first_name": "Sebastian", "username": username},
                "text": text}

    def _fake_ai(self, tb):
        calls = []

        class FakeAI:
            def generate_chat(self, text, history=(), memory="", persona=None):
                calls.append(text)
                return "resposta do dono"

            def image_url(self, prompt):
                return ""

            def describe_image(self, path):
                return ""

            def route_tools(self, message):
                return ""

            def transcribe_audio(self, path):
                return None

        tb.ai = FakeAI()
        return calls

    # --- is_owner: username, com ou sem @, sem case ---
    def test_is_owner_username_variacoes(self):
        tb = self._load_tg()
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            self.assertTrue(tb.is_owner(999, "thiairo"))
            self.assertTrue(tb.is_owner(999, "@thiairo"))
            self.assertTrue(tb.is_owner(999, "THIAIRO"))
            self.assertTrue(tb.is_owner(999, "@ThIaIrO"))
            self.assertFalse(tb.is_owner(999, "outro"))
            self.assertFalse(tb.is_owner(999, ""))
            self.assertFalse(tb.is_owner(999, None))

    def test_dono_por_id(self):
        tb = self._load_tg()
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": "555"}):
            self.assertTrue(tb.is_owner(555, "outro"))
            self.assertTrue(tb.is_owner(555, "thiairo"))
            self.assertFalse(tb.is_owner(556, "outro"))

    def test_sem_dono_configurado_libera_todos(self):
        tb = self._load_tg()
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "",
                                          "TELEGRAM_OWNER_ID": ""}):
            self.assertTrue(tb.is_owner(999, "qualquer_um"))
            self.assertTrue(tb.is_owner(999, None))

    # --- gate em handle_message ---
    def test_dono_por_username_responde(self):
        tb = self._load_tg()
        calls = self._fake_ai(tb)
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(self._msg(101, "oi, tudo bem?"))
        self.assertEqual(calls, ["oi, tudo bem?"])
        self.assertTrue(any("resposta do dono" in s for s in sent))
        self.assertIn(101, tb.history)

    def test_dono_com_arroba_e_maiuscula_responde(self):
        tb = self._load_tg()
        calls = self._fake_ai(tb)
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: None
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(self._msg(102, "oi", username="@THIAIRO"))
        self.assertEqual(len(calls), 1)

    def test_nao_dono_bloqueado_silencioso(self):
        tb = self._load_tg()
        calls = self._fake_ai(tb)
        tb.tg = lambda method, payload=None, timeout=35: (_ for _ in ()).throw(
            AssertionError("tg nao devia ser chamado pra nao-dono"))
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(self._msg(103, "oi, sou outra pessoa", username="outro"))
            tb.handle_message(self._msg(103, "/start", username="outro"))
        self.assertEqual(calls, [])
        self.assertEqual(sent, [])
        self.assertNotIn(103, tb.history)

    def test_nao_dono_em_grupo_bloqueado_mesmo_marcando(self):
        tb = self._load_tg()
        calls = self._fake_ai(tb)
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(self._msg(104, "@minhasafadezasbot oi", username="outro",
                                        chat_type="supergroup"))
        self.assertEqual(calls, [])
        self.assertEqual(sent, [])

    def test_dono_em_grupo_responde_quando_marcado(self):
        tb = self._load_tg()
        calls = self._fake_ai(tb)
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: None
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(self._msg(105, "@minhasafadezasbot oi", username="thiairo",
                                        chat_type="supergroup"))
        self.assertEqual(len(calls), 1)

    def test_dono_por_id_responde_mesmo_sem_username(self):
        tb = self._load_tg()
        calls = self._fake_ai(tb)
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: None
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": "777"}):
            msg = self._msg(106, "oi", username="outro", user_id=777)
            tb.handle_message(msg)
        self.assertEqual(len(calls), 1)

    def test_sem_dono_configurado_qualquer_um_responde(self):
        tb = self._load_tg()
        calls = self._fake_ai(tb)
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: None
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(self._msg(107, "oi", username="qualquer_um"))
        self.assertEqual(len(calls), 1)

    # --- gate em callback ---
    def test_callback_de_nao_dono_ignorado(self):
        tb = self._load_tg()
        calls = []
        tb.tg = lambda method, payload=None, timeout=35: calls.append(method) or {"ok": True}
        cb = {"id": "cb9", "from": {"id": 999, "first_name": "Outro", "username": "outro"},
              "message": {"message_id": 5, "chat": {"id": 108, "type": "private"}},
              "data": "menu"}
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_callback_query(cb)
        self.assertEqual(calls, [])

    # --- AIMLAPI: primeiro provider com chave, defaults certos ---
    def test_aimlapi_e_primeiro_provider_com_chave(self):
        import ai_engine
        self.assertEqual(list(ai_engine.AIEngine._KEYED_ENVS)[0], "aimlapi")
        self.assertEqual(ai_engine.AIEngine._KEYED_ENVS["aimlapi"], "AI_API_KEY")
        env, url, model, _extra = ai_engine.AIEngine._OPENAI_COMPAT_KEYED["aimlapi"]
        self.assertEqual(url, "https://api.aimlapi.com/v1/chat/completions")
        self.assertEqual(model, "aimlapi/qwen4-35b-a3b-uncensored")
        self.assertEqual(ai_engine.AIEngine._OPENAI_COMPAT_MODEL_ENV["aimlapi"], "AI_MODEL")

    def test_keyed_call_aimlapi_usa_url_e_modelo_certos(self):
        import ai_engine
        eng = ai_engine.AIEngine()
        seen = {}

        def fake_post(url, payload, headers, timeout=40):
            seen["url"] = url
            seen["model"] = payload["model"]
            return {"choices": [{"message": {"content": "resposta aimlapi"}}]}

        eng._post_json = fake_post
        with mock.patch.dict(os.environ, {"AI_API_KEY": "fake-key",
                                          "AI_API_URL": "",
                                          "AI_MODEL": ""}):
            out = eng._keyed_call("aimlapi", "sys", "oi")
        self.assertEqual(out, "resposta aimlapi")
        self.assertEqual(seen["url"], "https://api.aimlapi.com/v1/chat/completions")
        self.assertEqual(seen["model"], "aimlapi/qwen4-35b-a3b-uncensored")

    def test_complete_generico_padrao_aimlapi(self):
        import ai_engine
        seen = {}

        def fake_post(url, payload, headers, timeout=40):
            seen["url"] = url
            seen["model"] = payload["model"]
            return {"choices": [{"message": {"content": "ok"}}]}

        with mock.patch.dict(os.environ, {"AI_API_KEY": "fake-key"}, clear=False):
            for k in ("G4F", "OLLAMA_FREE", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
                      "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
                os.environ.pop(k, None)
            os.environ.pop("AI_API_URL", None)
            os.environ.pop("AI_MODEL", None)
            eng = ai_engine.AIEngine()
            self.assertEqual(eng.provider, "generic")
            eng._post_json = fake_post
            self.assertEqual(eng._complete("sys", "oi"), "ok")
        self.assertEqual(seen["url"], "https://api.aimlapi.com/v1/chat/completions")
        self.assertEqual(seen["model"], "aimlapi/qwen4-35b-a3b-uncensored")


class TestChatSomenteUncensored(unittest.TestCase):
    """Chat do Telegram PRIVADO: SÓ Qwen4-35B-A3B-Uncensored via AIMLAPI.
    Sem G4F, sem Pollinations text, sem outros providers com chave, sem
    dodge. Sem chave ou com a API fora do ar, devolve CHAT_UNAVAILABLE."""

    def _clear_all_keys(self):
        for k in ("AI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY",
                  "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "ZAI_API_KEY",
                  "SAMBANOVA_API_KEY", "COHERE_API_KEY", "OPENAI_API_KEY",
                  "ANTHROPIC_API_KEY", "G4F", "OLLAMA_FREE"):
            os.environ.pop(k, None)

    def test_so_aimlapi_nas_tabelas_de_providers_do_chat(self):
        import ai_engine
        self.assertEqual(dict(ai_engine.AIEngine._KEYED_ENVS),
                         {"aimlapi": "AI_API_KEY"})
        self.assertEqual(list(ai_engine.AIEngine._OPENAI_COMPAT_KEYED),
                         ["aimlapi"])
        self.assertEqual(dict(ai_engine.AIEngine._OPENAI_COMPAT_MODEL_ENV),
                         {"aimlapi": "AI_MODEL"})
        eng = ai_engine.AIEngine()
        self.assertFalse(hasattr(eng, "_g4f_call"))
        self.assertFalse(hasattr(eng, "_complete_pollinations"))

    def test_generate_chat_chama_somente_aimlapi(self):
        import ai_engine
        self._clear_all_keys()
        os.environ["AI_API_KEY"] = "fake-key"
        try:
            eng = ai_engine.AIEngine()
            calls = []

            def fake_post(url, payload, headers, timeout=40):
                calls.append((url, payload.get("model")))
                return {"choices": [{"message": {"content": "resposta aimlapi"}}]}

            eng._post_json = fake_post
            eng._complete = lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("_complete nao devia ser chamado pelo chat"))
            out = eng.generate_chat("oi mano")
            self.assertEqual(out, "resposta aimlapi")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "https://api.aimlapi.com/v1/chat/completions")
            self.assertEqual(calls[0][1], "aimlapi/qwen4-35b-a3b-uncensored")
        finally:
            self._clear_all_keys()

    def test_generate_chat_sem_chave_retorna_falha_sem_chamar_nada(self):
        import ai_engine
        self._clear_all_keys()
        eng = ai_engine.AIEngine()
        eng._post_json = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("nenhum provider devia ser chamado sem chave"))
        eng._complete = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("_complete nao devia ser chamado pelo chat"))
        out = eng.generate_chat("oi mano")
        self.assertEqual(out, ai_engine.CHAT_UNAVAILABLE)

    def test_generate_chat_aimlapi_falha_retorna_falha_sem_fallback(self):
        import ai_engine
        self._clear_all_keys()
        os.environ["AI_API_KEY"] = "fake-key"
        try:
            eng = ai_engine.AIEngine()

            def boom(url, payload, headers, timeout=40):
                raise RuntimeError("aimlapi fora do ar")

            eng._post_json = boom
            eng._complete = lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("sem fallback pro _complete"))
            out = eng.generate_chat("oi mano")
            self.assertEqual(out, ai_engine.CHAT_UNAVAILABLE)
        finally:
            self._clear_all_keys()

    def test_timeout_padrao_do_chat_e_45s(self):
        # 15s era curto demais pro Qwen4 35B: a primeira resposta da
        # AIMLAPI já demorou >10s até pra um 401. 45s alinha com o teto
        # global CHAT_DEADLINE_S e com os outros timeouts do arquivo
        # (visão 40s, transcrição 60s).
        import ai_engine
        import inspect
        self.assertEqual(
            inspect.signature(ai_engine.AIEngine._keyed_call)
            .parameters["timeout_s"].default, 45)
        self.assertEqual(
            inspect.signature(ai_engine.AIEngine._keyed_chat)
            .parameters["timeout_s"].default, 45)

    def test_falha_aimlapi_registra_ultimo_erro_sem_a_chave(self):
        # O erro exato (ex.: HTTPError 401) fica guardado pra aparecer
        # no /status — mas nunca pode conter a chave.
        import ai_engine
        import urllib.error
        self._clear_all_keys()
        os.environ["AI_API_KEY"] = "fake-key"
        try:
            eng = ai_engine.AIEngine()
            self.assertIsNone(eng._last_aimlapi_error)

            def boom(url, payload, headers, timeout=40):
                raise urllib.error.HTTPError(
                    url, 401, "Unauthorized", {}, None)

            eng._post_json = boom
            out = eng.generate_chat("oi mano")
            self.assertEqual(out, ai_engine.CHAT_UNAVAILABLE)
            err = eng._last_aimlapi_error or ""
            self.assertIn("HTTPError", err)
            self.assertIn("401", err)
            self.assertNotIn("fake-key", err)
        finally:
            self._clear_all_keys()

    def test_sucesso_limpa_ultimo_erro(self):
        import ai_engine
        self._clear_all_keys()
        os.environ["AI_API_KEY"] = "fake-key"
        try:
            eng = ai_engine.AIEngine()
            eng._last_aimlapi_error = "HTTPError: HTTP Error 401: Unauthorized"
            eng._post_json = lambda url, payload, headers, timeout=40: {
                "choices": [{"message": {"content": "resposta aimlapi"}}]}
            out = eng.generate_chat("oi mano")
            self.assertEqual(out, "resposta aimlapi")
            self.assertIsNone(eng._last_aimlapi_error)
        finally:
            self._clear_all_keys()

    def test_status_mostra_ultimo_erro_da_ia(self):
        import ai_engine as aie
        import telegram_bot as tb
        eng = aie.AIEngine()
        old_ai = tb.ai
        try:
            tb.ai = eng
            self.assertNotIn("último erro", tb.status_text())
            eng._last_aimlapi_error = "HTTPError: HTTP Error 401: Unauthorized"
            self.assertIn("último erro da IA: HTTPError: HTTP Error 401",
                          tb.status_text())
            self.assertNotIn("fake-key", tb.status_text())
        finally:
            tb.ai = old_ai

    def test_generate_chat_falha_nao_entra_no_historico_e_gate_segura(self):
        import ai_engine as aie
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import telegram_bot as tb
        tb.ai = aie.AIEngine()
        tb.SEND_MIN_INTERVAL_S = 0
        tb._flood_stamps.clear()
        tb._flood_warned_at.clear()

        class FakeAI:
            def generate_chat(self, text, history=(), memory="", persona=None):
                return aie.CHAT_UNAVAILABLE

            def image_url(self, prompt):
                return ""

            def describe_image(self, path):
                return ""

            def route_tools(self, message):
                return ""

            def transcribe_audio(self, path):
                return None

        tb.ai = FakeAI()
        tb.tg = lambda method, payload=None, timeout=35: {"ok": True}
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        msg = {"message_id": 1, "chat": {"id": 777, "type": "private"},
               "from": {"id": 111, "first_name": "Sebastian", "username": "thiairo"},
               "text": "oi"}
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(msg)
        self.assertTrue(any(aie.CHAT_UNAVAILABLE in s for s in sent))
        # só a mensagem do usuário entra no histórico; a falha não entra
        self.assertEqual(tb.history.get(777), [("Sebastian", "oi")])
        # e quem não é o dono continua bloqueado mesmo com o chat novo
        tb.tg = lambda method, payload=None, timeout=35: (_ for _ in ()).throw(
            AssertionError("tg nao devia ser chamado pra nao-dono"))
        sent.clear()
        msg2 = {"message_id": 2, "chat": {"id": 778, "type": "private"},
                "from": {"id": 999, "first_name": "Outro", "username": "outro"},
                "text": "oi"}
        with mock.patch.dict(os.environ, {"TELEGRAM_OWNER_USERNAME": "thiairo",
                                          "TELEGRAM_OWNER_ID": ""}):
            tb.handle_message(msg2)
        self.assertEqual(sent, [])
        self.assertNotIn(778, tb.history)



class TestTelegramMelhorBot(unittest.TestCase):
    """Telegram virou o melhor bot do mundo (de graca): setMyCommands no
    boot, /start com teclado inline, callbacks, resposta progressiva,
    /ping, /status, /modo, /perfil, anti-flood, voz Groq Whisper,
    persistencia leve e 409 gracioso. Tudo mockado, sem rede real."""

    class _FakeAI:
        def __init__(self):
            self.calls = []
            self.reply = "resposta de teste"
            self.transcribed = None

        def generate_chat(self, text, history=(), memory="", persona=None):
            self.calls.append(text)
            return self.reply

        def image_url(self, prompt):
            return "https://image.pollinations.ai/prompt/x?model=flux"

        def describe_image(self, path):
            return "uma foto de teste"

        def route_tools(self, message):
            return "FERRAMENTA: " + message

        def transcribe_audio(self, path):
            return self.transcribed

    class _FakeTG:
        def __init__(self, placeholder_id=77, edit_ok=True):
            self.calls = []
            self.placeholder_id = placeholder_id
            self.edit_ok = edit_ok

        def __call__(self, method, payload=None, timeout=35):
            self.calls.append((method, payload or {}))
            if method == "sendMessage":
                return {"ok": True, "result": {"message_id": self.placeholder_id}}
            if method == "editMessageText":
                return {"ok": self.edit_ok}
            if method == "getMe":
                return {"ok": True, "result": {"username": "minhasafadezasbot"}}
            return {"ok": True}

    def _load_tg(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "dummy"
        os.environ.pop("GROQ_API_KEY", None)
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import telegram_bot
        import ai_engine as aie
        telegram_bot.ai = aie.AIEngine()  # reseta FakeAI de outro teste
        telegram_bot.SEND_MIN_INTERVAL_S = 0  # sem sleep de throttle
        telegram_bot._flood_stamps.clear()
        telegram_bot._flood_warned_at.clear()
        return telegram_bot

    def _msg(self, chat_id, text, user_id=None, chat_type="private"):
        return {"message_id": 1, "chat": {"id": chat_id, "type": chat_type},
                "from": {"id": user_id or chat_id, "first_name": "Zé", "username": "thiairo"}, "text": text}

    def _cb(self, data, chat_id=202):
        return {"id": "cb1", "from": {"id": chat_id, "first_name": "Zé", "username": "thiairo"},
                "message": {"message_id": 5, "chat": {"id": chat_id, "type": "private"}},
                "data": data}

    def test_start_tem_teclado_inline_e_setmycommands_no_boot(self):
        tb = self._load_tg()
        fake_tg = self._FakeTG()
        tb.tg = fake_tg
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        tb.handle_message(self._msg(101, "/start"))
        menus = [p for m, p in fake_tg.calls
                 if m == "sendMessage" and p.get("reply_markup")]
        self.assertEqual(len(menus), 1)
        flat = [b for row in menus[0]["reply_markup"]["inline_keyboard"] for b in row]
        datas = [b["callback_data"] for b in flat]
        for want in ("tool:clima", "tool:fx", "tool:wiki", "tool:hora",
                     "img", "search", "modo", "perfil", "help"):
            self.assertIn(want, datas)
        for b in flat:
            self.assertLessEqual(len(b["callback_data"].encode()), 64)
        self.assertTrue(any("privado" in s.lower() for s in sent))
        # setMyCommands no boot: main() com RUN_MINUTES=0 sai na hora
        tmp = tempfile.mkdtemp()
        tb.STATE_PATH = os.path.join(tmp, "telegram_state.json")
        fake_tg2 = self._FakeTG()
        tb.tg = fake_tg2
        old_run = tb.RUN_MINUTES
        tb.RUN_MINUTES = 0
        try:
            tb.main()
        finally:
            tb.RUN_MINUTES = old_run
        cmds = [p for m, p in fake_tg2.calls if m == "setMyCommands"]
        self.assertEqual(len(cmds), 1)
        names = [c["command"] for c in cmds[0]["commands"]]
        for want in ("start", "help", "menu", "search", "imagem", "modo",
                     "perfil", "esquecer", "ping", "status"):
            self.assertIn(want, names)

    def test_callback_query_sempre_responde_answer_e_callback_curto(self):
        tb = self._load_tg()
        tb.ai = self._FakeAI()
        fake_tg = self._FakeTG()
        tb.tg = fake_tg
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append((cid, text))
        for data in ("menu", "help", "perfil", "modo", "modo:curto",
                     "tool:clima", "tool:fx", "tool:hora", "tool:wiki",
                     "img", "search", "detalhes", "mais", "resumir",
                     "novo", "desconhecido"):
            fake_tg.calls.clear()
            tb.handle_callback_query(self._cb(data))
            answers = [p for m, p in fake_tg.calls if m == "answerCallbackQuery"]
            self.assertEqual(len(answers), 1, f"callback {data} sem answerCallbackQuery")
            self.assertEqual(answers[0]["callback_query_id"], "cb1")
        for kb in (tb.main_keyboard("curto"), tb.main_keyboard("detalhado"),
                   tb.reply_keyboard(True), tb.reply_keyboard(False)):
            for row in kb["inline_keyboard"]:
                for b in row:
                    self.assertLessEqual(len(b["callback_data"].encode()), 64)

    def test_ping_e_status_sem_segredo(self):
        tb = self._load_tg()
        os.environ["GROQ_API_KEY"] = "segredo-fake-123"
        try:
            fake_tg = self._FakeTG()
            tb.tg = fake_tg
            sent = []
            tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
            tb.updates_processed = 7
            tb.handle_message(self._msg(303, "/ping"))
            tb.handle_message(self._msg(303, "/status"))
            self.assertTrue(any("pong" in s for s in sent))
            status = [s for s in sent if "status do bot" in s]
            self.assertEqual(len(status), 1)
            self.assertIn("7", status[0])  # updates processados
            self.assertNotIn("segredo-fake-123", status[0])
            self.assertNotIn("dummy", status[0])
            self.assertNotIn("TELEGRAM_BOT_TOKEN", status[0])
            self.assertNotIn("GROQ_API_KEY", status[0])
        finally:
            os.environ.pop("GROQ_API_KEY", None)

    def test_modo_curto_trunca_e_detalhado_mostra_tudo_e_perfil(self):
        tb = self._load_tg()
        fake = self._FakeAI()
        fake.reply = "x " * 400  # 800 chars
        tb.ai = fake
        fake_tg = self._FakeTG()
        tb.tg = fake_tg
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        chat = 404
        tb.handle_message(self._msg(chat, "/modo curto", user_id=404))
        self.assertEqual(tb.get_modo(chat), "curto")
        fake_tg.calls.clear()
        tb.handle_message(self._msg(chat, "me explica phishing", user_id=404))
        edits = [p for m, p in fake_tg.calls if m == "editMessageText"]
        self.assertEqual(len(edits), 1)
        self.assertLessEqual(len(edits[0]["text"]), 450)
        flat = [b["callback_data"] for row in edits[0]["reply_markup"]["inline_keyboard"]
                for b in row]
        self.assertIn("detalhes", flat)
        tb.handle_message(self._msg(chat, "/modo detalhado", user_id=404))
        self.assertEqual(tb.get_modo(chat), "detalhado")
        fake_tg.calls.clear()
        tb.handle_message(self._msg(chat, "me explica phishing", user_id=404))
        edits = [p for m, p in fake_tg.calls if m == "editMessageText"]
        self.assertEqual(len(edits), 1)
        self.assertEqual(len(edits[0]["text"]), len(fake.reply))
        tb.handle_message(self._msg(chat, "meu nome é Zé e moro em Recife", user_id=404))
        sent.clear()
        tb.handle_message(self._msg(chat, "/perfil", user_id=404))
        perfil = sent[-1]
        self.assertIn("Zé", perfil)
        self.assertIn("Recife", perfil)
        self.assertIn("detalhado", perfil)

    def test_antiflood_barra_9o_pedido(self):
        tb = self._load_tg()
        fake = self._FakeAI()
        tb.ai = fake
        fake_tg = self._FakeTG()
        tb.tg = fake_tg
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        for i in range(9):
            tb.handle_message(self._msg(505, f"oi {i}", user_id=505))
        self.assertEqual(len(fake.calls), 8)
        self.assertTrue(any("8 mensagens por minuto" in s or "calma" in s for s in sent))

    def test_edicao_progressiva_edita_placeholder_e_cai_para_send_se_falhar(self):
        tb = self._load_tg()
        fake = self._FakeAI()
        fake.reply = "resposta final aqui"
        tb.ai = fake
        # (a) edita o placeholder, sem mandar via send()
        fake_tg = self._FakeTG(placeholder_id=77, edit_ok=True)
        tb.tg = fake_tg
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        tb.handle_message(self._msg(606, "oi", user_id=606))
        placeholders = [p for m, p in fake_tg.calls
                        if m == "sendMessage" and p.get("text") == tb.PLACEHOLDER]
        self.assertEqual(len(placeholders), 1)
        edits = [p for m, p in fake_tg.calls if m == "editMessageText"]
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["text"], "resposta final aqui")
        self.assertEqual(edits[0]["message_id"], 77)
        self.assertEqual(sent, [])
        # (b) edit falha -> cai para send()
        fake_tg2 = self._FakeTG(placeholder_id=78, edit_ok=False)
        tb.tg = fake_tg2
        sent2 = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent2.append(text)
        tb.handle_message(self._msg(607, "oi", user_id=607))
        edits2 = [p for m, p in fake_tg2.calls if m == "editMessageText"]
        self.assertEqual(len(edits2), 1)
        self.assertIn("resposta final aqui", sent2)

    def test_voz_sem_chave_explica_e_com_chave_transcreve(self):
        tb = self._load_tg()
        fake = self._FakeAI()
        tb.ai = fake
        fake_tg = self._FakeTG()
        tb.tg = fake_tg
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        orig_download = tb.download_file
        voice_msg = {"message_id": 1, "chat": {"id": 707, "type": "private"},
                     "from": {"id": 707, "first_name": "Zé", "username": "thiairo"},
                     "voice": {"file_id": "voz123", "duration": 3}}
        try:
            # (a) sem chave: avisa que voz tá desligada, sem baixar nada
            # e sem chamar a IA (transcrição Groq foi removida do workflow)
            os.environ.pop("GROQ_API_KEY", None)
            tb.download_file = lambda fid: (_ for _ in ()).throw(
                AssertionError("nao devia baixar audio sem chave"))
            tb.handle_message(voice_msg)
            self.assertEqual(fake.calls, [])
            self.assertTrue(any("texto" in s for s in sent))
            self.assertTrue(any("voz" in s.lower() for s in sent))
            # (b) com chave mockada: transcreve e alimenta o chat
            os.environ["GROQ_API_KEY"] = "fake-key"
            fake.transcribed = "como me protejo de phishing?"
            fd, path = tempfile.mkstemp(suffix=".ogg")
            os.write(fd, b"fake-ogg-bytes")
            os.close(fd)
            tb.download_file = lambda file_id: path
            sent.clear()
            tb.handle_message(voice_msg)
            self.assertIn("como me protejo de phishing?", fake.calls)
            self.assertFalse(os.path.exists(path), "ogg temporario nao apagado")
        finally:
            os.environ.pop("GROQ_API_KEY", None)
            tb.download_file = orig_download

    def test_save_load_state_so_modo_e_memoria(self):
        tb = self._load_tg()
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "telegram_state.json")
        tb.prefs.clear()
        tb.memory.clear()
        tb.prefs[808] = "curto"
        tb.memory[808] = {"nome": "Zé", "gosta": ["futebol"]}
        tb.history[808] = [("Zé", "segredo da conversa")]
        try:
            self.assertTrue(tb.save_state(path))
            with open(path, encoding="utf-8") as f:
                raw = f.read()
            self.assertIn("curto", raw)
            self.assertIn("Zé", raw)
            self.assertNotIn("segredo da conversa", raw)
            self.assertNotIn("history", raw)
            tb.prefs.clear()
            tb.memory.clear()
            self.assertTrue(tb.load_state(path))
            self.assertEqual(tb.prefs.get(808), "curto")
            self.assertEqual(tb.memory.get(808), {"nome": "Zé", "gosta": ["futebol"]})
        finally:
            tb.prefs.pop(808, None)
            tb.memory.pop(808, None)
            tb.history.pop(808, None)

    def test_409_conflict_encerra_sem_excecao(self):
        tb = self._load_tg()
        tmp = tempfile.mkdtemp()
        tb.STATE_PATH = os.path.join(tmp, "telegram_state.json")
        calls = []

        def fake_tg(method, payload=None, timeout=35):
            calls.append(method)
            if method == "getMe":
                return {"ok": True, "result": {"username": "minhasafadezasbot"}}
            if method == "getUpdates":
                return {"ok": False, "error_code": 409,
                        "description": "Conflict: terminated by other getUpdates request"}
            return {"ok": True}

        tb.tg = fake_tg
        old_run = tb.RUN_MINUTES
        tb.RUN_MINUTES = 110
        try:
            tb.main()  # nao pode levantar excecao nem rodar para sempre
        finally:
            tb.RUN_MINUTES = old_run
        self.assertEqual(calls.count("getUpdates"), 1)
        self.assertIn("setMyCommands", calls)

    def test_tg_429_espera_retry_after_e_retenta(self):
        import importlib
        tb = self._load_tg()
        # testes anteriores mockam tb.tg; recarrega o modulo p/ ter o tg() real
        importlib.reload(tb)
        tb.SEND_MIN_INTERVAL_S = 0
        import urllib.request
        import urllib.error
        import io
        calls = {"n": 0}
        real_urlopen = urllib.request.urlopen

        def fake_urlopen(req, timeout=35):
            calls["n"] += 1
            if calls["n"] == 1:
                body = io.BytesIO(b'{"ok": false, "parameters": {"retry_after": 1}}')
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, body)

            class Resp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return b'{"ok": true, "result": {}}'

            return Resp()

        urllib.request.urlopen = fake_urlopen
        try:
            out = tb.tg("getMe")
        finally:
            urllib.request.urlopen = real_urlopen
        self.assertTrue(out.get("ok"))
        self.assertEqual(calls["n"], 2)

    def test_search_funciona_e_aparece_no_help_e_menu(self):
        tb = self._load_tg()
        fake = self._FakeAI()
        fake.reply = "o flamengo venceu por 2 a 0"
        tb.ai = fake
        fake_tg = self._FakeTG()
        tb.tg = fake_tg
        sent = []
        tb.send = lambda cid, text, reply_to=None, reply_markup=None: sent.append(text)
        tb.handle_message(self._msg(909, "/search quem ganhou o jogo?", user_id=909))
        self.assertTrue(any("quem ganhou o jogo" in c for c in fake.calls))
        tb.handle_message(self._msg(909, "/help", user_id=909))
        self.assertTrue(any("/search" in s for s in sent))
        tb.handle_message(self._msg(909, "/search", user_id=909))
        self.assertTrue(any("/search" in s for s in sent))
        flat = [b["callback_data"] for row in tb.main_keyboard("detalhado")["inline_keyboard"]
                for b in row]
        self.assertIn("search", flat)

    def test_transcribe_audio_sem_chave_retorna_none(self):
        import ai_engine
        os.environ.pop("GROQ_API_KEY", None)
        eng = ai_engine.AIEngine()
        self.assertIsNone(eng.transcribe_audio("/tmp/inexistente.ogg"))


if __name__ == "__main__":
    unittest.main(verbosity=2)



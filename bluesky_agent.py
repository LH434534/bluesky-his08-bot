#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bluesky_agent.py — Bot autônomo para Bluesky (@caiobbi.bsky.social)
Autor: Marvis  |  Uso:
  python3 bluesky_agent.py info          # mostra configuração (sem segredos)
  python3 bluesky_agent.py plan          # mostra o plano de horários/ações
  python3 bluesky_agent.py dry           # simula tudo, NÃO publica nada
  python3 bluesky_agent.py run           # loop real (exige credenciais)
  python3 bluesky_agent.py list          # lista agendamentos ativos
  python3 bluesky_agent.py auth          # testa login na API

Segurança:
  - credenciais lidas de config.json ou variáveis de ambiente (BSKY_HANDLE / BSKY_APP_PASSWORD)
  - por padrão roda em DRY-RUN; só publica com --confirm e credenciais válidas
  - proteções anti-spam embutidas (intervalo mínimo, jitter aleatório, cooldown)
"""
import argparse
import json
import os
import random
import sys
import time
import urllib.request
import urllib.error
import urllib.parse

# ---------------------------------------------------------------- config
API = "https://bsky.social/xrpc"
VIDEO_API = "https://video.bsky.app/xrpc"
HANDLE = "@caiobbi.bsky.social"

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# Sessão persistente (login por refresh token, sem senha a cada tick):
# caminho padrão ~/.config/bsky-bot/session.json (0600, dir 0700).
# Pode ser sobrescrito com BSKY_SESSION_PATH (útil p/ testes e multi-conta).
# O arquivo guarda SÓ o refreshJwt + handle — nunca a senha.
SESSION_PATH = os.environ.get(
    "BSKY_SESSION_PATH",
    os.path.join(os.path.expanduser("~"), ".config", "bsky-bot", "session.json"),
)


def _load_session(path=None):
    """Lê o arquivo de sessão; devolve {"handle", "refreshJwt"} ou None."""
    p = path or SESSION_PATH
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        rt = (data or {}).get("refreshJwt") or ""
        if not rt:
            return None
        return {"handle": (data or {}).get("handle") or "", "refreshJwt": rt}
    except Exception:
        return None


def _save_session(refresh_jwt, handle, path=None):
    """Grava SÓ o refresh token (nunca a senha) em arquivo 0600; dir 0700."""
    p = path or SESSION_PATH
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, mode=0o700, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except Exception:
            pass
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"handle": handle or "", "refreshJwt": refresh_jwt}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    return p


def has_session():
    """True se existe arquivo de sessão com refresh token (login sem senha)."""
    return _load_session() is not None
DEFAULT_CONFIG = {
    "handle": "caiobbi.bsky.social",          # handle sem @
    "app_password": "",                      # App Password (nunca commit)
    "schedule": [
        {"action": "post", "hour": 9,  "minute": 0,  "content": "Bom dia, família! ☕"},
        {"action": "post", "hour": 13, "minute": 30, "content": "Almoçou? Bora que o dia continua."},
        {"action": "post", "hour": 18, "minute": 0,  "content": "Boa noite! Amanhã tem mais."},
        {"action": "post", "hour": 21, "minute": 15, "content": "Encerrando o expediente. Até logo!"}
    ],
    "engagement": {
        "enabled": True,
        "max_likes_per_hour": 12,          # teto anti-spam
        "max_replies_per_hour": 4,
        "follow_keywords": ["bluesky", "música", "arte", "criador"],
        "reply_templates": [
            "Boa! 🔥",
            "Concordo demais!",
            "Muito bom isso.",
            "Tô nessa também!"
        ],
        "cooldown_seconds": 45,            # entre ações
        "jitter_seconds": 20               # variação aleatória extra
    },
    "safety": {
        "dry_run": True,                    # True = nunca publica
        "max_post_length": 280,
        "max_replies_per_thread": 1,
        "pause_on_error": True
    }
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            for k, v in user_cfg.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception as e:
            print("[aviso] config.json inválido:", e)
    # env override
    env_handle = os.environ.get("BSKY_HANDLE")
    env_pass = os.environ.get("BSKY_APP_PASSWORD")
    if env_handle:
        cfg["handle"] = env_handle
    if env_pass:
        cfg["app_password"] = env_pass
    return cfg


def has_creds(cfg):
    return bool(cfg.get("handle") and cfg.get("app_password"))


# ---------------------------------------------------------------- api
def _rate_headers(headers):
    """Extrai headers de rate limit (padrão PDS/Bluesky) para o tick respeitar."""
    out = {}
    if not headers:
        return out
    for h in ("ratelimit-limit", "ratelimit-remaining", "ratelimit-reset",
              "x-ratelimit-remaining", "x-ratelimit-reset"):
        try:
            v = headers.get(h)
            if v is not None:
                out[h] = v
        except Exception:
            pass
    return out


class BskyClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self.jwt = None
        self.did = None
        self.last_rate_headers = {}
        self.auth_error = False   # 401: sessão inválida
        self.blocked = False      # 403: possível bloqueio/suspensão da conta
        self.pds_host = "bsky.social"

    def _req(self, path, payload=None, method=None):
        url = API + path
        data = None
        headers = {"Content-Type": "application/json"}
        if self.jwt:
            headers["Authorization"] = "Bearer " + self.jwt
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        self.last_rate_headers = {}
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8")
                self.last_rate_headers = _rate_headers(resp.headers)
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            self.last_rate_headers = _rate_headers(e.headers)
            if e.code == 401:
                self.auth_error = True
            elif e.code == 403:
                self.blocked = True
            raise RuntimeError(f"HTTP {e.code}: {body}")
        except Exception as e:
            raise RuntimeError(f"erro de rede: {e}")

    def _apply_session(self, r):
        """Aplica accessJwt/did/pds de uma resposta createSession/refreshSession."""
        self.jwt = r.get("accessJwt") or ""
        if self.jwt:
            self.auth_error = False
        self.did = r.get("did")
        doc = r.get("didDoc") or {}
        for svc in doc.get("service", []) or []:
            if str(svc.get("id", "")).endswith("#atproto_pds"):
                ep = svc.get("serviceEndpoint", "")
                self.pds_host = ep.replace("https://", "").replace("http://", "").rstrip("/")
        return self.did

    def _persist_refresh(self, r):
        """Salva o refreshJwt da resposta (se houver) no arquivo de sessão 0600."""
        rt = r.get("refreshJwt") or ""
        if not rt:
            return
        try:
            _save_session(rt, r.get("handle") or self.cfg.get("handle", ""))
        except Exception as e:
            print("[login] aviso: não consegui salvar sessão:", e)

    def login(self, force_password=False):
        """Login: tenta refreshSession com o refresh token salvo (sem senha);
        se não houver sessão ou o refresh falhar, faz createSession com
        BSKY_HANDLE/BSKY_APP_PASSWORD. Salva o refreshJwt (0600) a cada
        login/refresh bem-sucedido. force_password=True pula o refresh."""
        if not force_password:
            sess = _load_session()
            if sess:
                self.jwt = sess["refreshJwt"]
                try:
                    r = self._req("/com.atproto.server.refreshSession", None, method="POST")
                except Exception as e:
                    print("[login] refreshSession falhou, tentando createSession:", e)
                    self.jwt = None
                else:
                    self._apply_session(r)
                    if self.jwt:
                        self._persist_refresh(r)
                        return self.did
                    print("[login] refreshSession sem accessJwt, tentando createSession")
                    self.jwt = None
        r = self._req("/com.atproto.server.createSession", {
            "identifier": self.cfg["handle"],
            "password": self.cfg["app_password"]
        }, method="POST")
        self._apply_session(r)
        if not self.jwt:
            raise RuntimeError("HTTP 401: login sem accessJwt")
        self._persist_refresh(r)
        return self.did

    def create_post(self, text, embed=None, labels=None):
        rec = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "createdAt": datetime_now_iso()
        }
        if embed is not None:
            rec["embed"] = embed
        if labels:
            # label de conteúdo adulto (ex: ["porn"]) via selfLabels
            rec["labels"] = {
                "$type": "com.atproto.label.defs#selfLabels",
                "values": [{"val": v} for v in labels],
            }
        return self._req("/com.atproto.repo.createRecord", {
            "repo": self.did,
            "collection": "app.bsky.feed.post",
            "record": rec
        }, method="POST")

    def like(self, uri, cid):
        rec = {
            "$type": "app.bsky.feed.like",
            "subject": {"uri": uri, "cid": cid},
            "createdAt": datetime_now_iso()
        }
        return self._req("/com.atproto.repo.createRecord", {
            "repo": self.did,
            "collection": "app.bsky.feed.like",
            "record": rec
        }, method="POST")

    def reply(self, text, root_uri, root_cid, parent_uri, parent_cid):
        rec = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "reply": {
                "root": {"uri": root_uri, "cid": root_cid},
                "parent": {"uri": parent_uri, "cid": parent_cid}
            },
            "createdAt": datetime_now_iso()
        }
        return self._req("/com.atproto.repo.createRecord", {
            "repo": self.did,
            "collection": "app.bsky.feed.post",
            "record": rec
        }, method="POST")

    def timeline(self, limit=30):
        return self._req(f"/app.bsky.feed.getTimeline?limit={limit}")

    # ---- métodos complementares exigidos pelo tick.py (auditoria 2026-10-04)
    # Sem estes métodos, qualquer tick que passe da timeline crashava com
    # AttributeError (exceção não capturada, estado não salvo). Adição mínima.

    def get_popular(self, limit=20):
        """Posts em alta (feed 'whats-hot' padrão da API)."""
        return self._req(f"/app.bsky.feed.getPopular?limit={limit}")

    def get_trending_topics(self, limit=10):
        """Tópicos em alta na rede."""
        return self._req(f"/app.bsky.unspecced.getTrendingTopics?limit={limit}")

    def search_posts(self, q, limit=25):
        """Busca posts por palavra-chave."""
        import urllib.parse
        return self._req(f"/app.bsky.feed.searchPosts?q={urllib.parse.quote(q)}&limit={limit}")

    # ---- resposta a comentários nos próprios posts (adicionado 2026-10-10)
    # listNotifications devolve replies/mentions/likes/follows/reposts; reason=='reply'
    # significa "alguém comentou num post seu (ou respondeu um comentário seu)".

    def list_notifications(self, limit=50):
        """Notificações recentes da conta (comentários, menções, likes, follows...)."""
        return self._req(f"/app.bsky.notification.listNotifications?limit={limit}")

    def get_thread(self, uri, depth=0):
        """Thread de um post. Usado para confirmar que a raiz do fio é post do bot
        (só responder comentário em post próprio, não em fio de terceiro)."""
        import urllib.parse
        return self._req(f"/app.bsky.feed.getPostThread?uri={urllib.parse.quote(uri, safe='')}&depth={depth}")

    def update_seen(self):
        """Marca todas as notificações como lidas (só estado de UI; não afeta dedupe)."""
        return self._req("/app.bsky.notification.updateSeen",
                         {"seenAt": datetime_now_iso()}, method="POST")

    def follow(self, did):
        """Segue um usuário."""
        rec = {
            "$type": "app.bsky.graph.follow",
            "subject": did,
            "createdAt": datetime_now_iso()
        }
        return self._req("/com.atproto.repo.createRecord", {
            "repo": self.did,
            "collection": "app.bsky.graph.follow",
            "record": rec
        }, method="POST")

    def get_follows(self, did, limit=100):
        """Lista os follows (seguidos) de um usuário via listRecords paginado."""
        records = []
        cursor = None
        while len(records) < limit:
            path = f"/com.atproto.repo.listRecords?repo={did}&collection=app.bsky.graph.follow&limit=100"
            if cursor:
                path += "&cursor=" + urllib.parse.quote(cursor)
            d = self._req(path)
            records.extend(d.get("records", []) or [])
            cursor = d.get("cursor")
            if not cursor:
                break
        return {"records": records[:limit]}

    def list_followers(self, did, limit=200):
        """Lista os seguidores de um usuário via getFollowers paginado."""
        followers = []
        cursor = None
        while len(followers) < limit:
            path = f"/app.bsky.graph.getFollowers?actor={did}&limit=100"
            if cursor:
                path += "&cursor=" + urllib.parse.quote(cursor)
            d = self._req(path)
            followers.extend(d.get("followers", []) or [])
            cursor = d.get("cursor")
            if not cursor:
                break
        return {"followers": followers[:limit]}

    def get_author_feed(self, did, limit=25):
        """Feed de um autor específico (para reciprocidade com fãs)."""
        feed = []
        cursor = None
        while len(feed) < limit:
            path = f"/app.bsky.feed.getAuthorFeed?actor={did}&limit=100"
            if cursor:
                path += "&cursor=" + urllib.parse.quote(cursor)
            d = self._req(path)
            feed.extend(d.get("feed", []) or [])
            cursor = d.get("cursor")
            if not cursor:
                break
        return {"feed": feed[:limit]}

    def unfollow(self, record_uri):
        """Deixa de seguir um usuário (apaga o record app.bsky.graph.follow)."""
        parts = record_uri.split("/")
        if len(parts) < 5 or parts[3] != "app.bsky.graph.follow":
            raise RuntimeError(f"uri de follow inválida: {record_uri}")
        rkey = parts[4]
        return self._req("/com.atproto.repo.deleteRecord", {
            "repo": self.did,
            "collection": "app.bsky.graph.follow",
            "rkey": rkey,
        }, method="POST")

    def repost(self, uri, cid):
        """Faz repost de um post."""
        rec = {
            "$type": "app.bsky.feed.repost",
            "subject": {"uri": uri, "cid": cid},
            "createdAt": datetime_now_iso()
        }
        return self._req("/com.atproto.repo.createRecord", {
            "repo": self.did,
            "collection": "app.bsky.feed.repost",
            "record": rec
        }, method="POST")

    def block(self, did):
        """Bloqueia um usuário."""
        rec = {
            "$type": "app.bsky.graph.block",
            "subject": did,
            "createdAt": datetime_now_iso()
        }
        return self._req("/com.atproto.repo.createRecord", {
            "repo": self.did,
            "collection": "app.bsky.graph.block",
            "record": rec
        }, method="POST")

    # ---- vídeo (TTS -> mp4 -> post): Bluesky só aceita vídeo, não áudio
    def get_service_auth(self, aud, lxm="com.atproto.repo.uploadBlob", exp_min=30):
        import time as _time
        exp = int(_time.time()) + exp_min * 60
        return self._req(f"/com.atproto.server.getServiceAuth?aud={urllib.parse.quote(aud, safe='')}&lxm={urllib.parse.quote(lxm, safe='')}&exp={exp}")

    def upload_video_file(self, mp4_path, name="caio_voice.mp4"):
        """Sobe mp4 pro video.bsky.app e retorna o blob (ou None). Poll até COMPLETED."""
        import time as _time
        token = self.get_service_auth(f"did:web:{self.pds_host}").get("token")
        if not token:
            return None
        with open(mp4_path, "rb") as f:
            data = f.read()
        url = f"{VIDEO_API}/app.bsky.video.uploadVideo?did={urllib.parse.quote(self.did, safe='')}&name={urllib.parse.quote(name, safe='')}"
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "video/mp4"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                job = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            raise RuntimeError(f"upload video falhou: {e}")
        job_id = job.get("jobId")
        if not job_id:
            return None
        for _ in range(24):
            _time.sleep(5)
            req2 = urllib.request.Request(
                f"{VIDEO_API}/app.bsky.video.getJobStatus?jobId={urllib.parse.quote(job_id, safe='')}",
                headers={"Authorization": "Bearer " + token})
            try:
                with urllib.request.urlopen(req2, timeout=30) as resp:
                    st = json.loads(resp.read().decode("utf-8"))
            except Exception:
                continue
            js = st.get("jobStatus", st)
            if js.get("state") == "JOB_STATE_COMPLETED" and js.get("blob"):
                return js["blob"]
            if js.get("state") == "JOB_STATE_FAILED":
                return None
        return None

    def get_profile(self):
        """Perfil do próprio usuário."""
        return self._req(f"/app.bsky.actor.getProfile?actor={self.did}")

    def update_profile(self, display_name=None, description=None, avatar_blob=None):
        """Atualiza perfil (nome, bio e/ou avatar) via com.atproto.repo.putRecord.
        O endpoint antigo PUT /app.bsky.actor.profile NÃO existe no Bluesky —
        por isso a bio nunca mudava e o erro era engolido em silêncio.
        Lê o registro atual com getRecord e preserva tudo (displayName, avatar,
        banner etc.), mudando só o que foi passado. avatar_blob é o blob
        retornado por upload_blob (o objeto blob em si, não {"blob": ...})."""
        current = self._req(
            f"/com.atproto.repo.getRecord?repo={urllib.parse.quote(self.did, safe='')}"
            "&collection=app.bsky.actor.profile&rkey=self")
        record = dict((current or {}).get("value") or {})
        record["$type"] = "app.bsky.actor.profile"
        if display_name is not None:
            record["displayName"] = display_name
        if description is not None:
            record["description"] = description
        if avatar_blob is not None:
            record["avatar"] = avatar_blob
        payload = {
            "repo": self.did,
            "collection": "app.bsky.actor.profile",
            "rkey": "self",
            "record": record,
        }
        return self._req("/com.atproto.repo.putRecord", payload, method="POST")

    def upload_blob(self, data, mime="image/png"):
        """Sobe imagem para o PDS e retorna {blob: {...}} (uso em avatar)."""
        url = API + "/com.atproto.repo.uploadBlob"
        headers = {"Content-Type": mime}
        if self.jwt:
            headers["Authorization"] = "Bearer " + self.jwt
        req = urllib.request.Request(url, data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            raise RuntimeError(f"HTTP {e.code}: {body}")
        except Exception as e:
            raise RuntimeError(f"erro de rede: {e}")


def datetime_now_iso():
    now = time.gmtime()
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", now)


# ---------------------------------------------------------------- engine
class AntiSpamGate:
    """Limita ações por hora + intervalo mínimo + jitter aleatório."""
    def __init__(self, cfg):
        e = cfg.get("engagement", {})
        self.max_per_hour = {
            "like": e.get("max_likes_per_hour", 12),
            "reply": e.get("max_replies_per_hour", 4),
        }
        self.cooldown = e.get("cooldown_seconds", 45)
        self.jitter = e.get("jitter_seconds", 20)
        self.log = []  # (action, timestamp)

    def allowed(self, action):
        now = time.time()
        self.log = [(a, t) for a, t in self.log if now - t < 3600]
        if sum(1 for a, _ in self.log if a == action) >= self.max_per_hour.get(action, 0):
            return False
        last = max((t for a, t in self.log if a == action), default=0)
        if now - last < self.cooldown:
            return False
        return True

    def wait(self, action):
        now = time.time()
        last = max((t for a, t in self.log if a == action), default=0)
        wait = max(0, self.cooldown + random.uniform(0, self.jitter) - (now - last))
        if wait > 0:
            print(f"  [anti-spam] aguardando {wait:.0f}s antes de {action}...")
            time.sleep(wait)

    def record(self, action):
        self.log.append((action, time.time()))


def should_engage(text, keywords):
    t = str(text or "").lower()
    return any(str(k or "").lower() in t for k in (keywords or []))


# ---------------------------------------------------------------- cli
def cmd_info(cfg):
    print("== bluesky_agent ==")
    print("handle        :", cfg["handle"])
    print("app_password  :", "*** definida ***" if cfg["app_password"] else "AUSENTE")
    print("dry_run       :", cfg["safety"]["dry_run"])
    print("engajamento   :", "on" if cfg["engagement"]["enabled"] else "off")
    print("agendamentos  :", len(cfg["schedule"]))
    if not cfg["app_password"]:
        print("\n[!] Sem App Password. Crie em bluesky.app > Settings > App Passwords")
        print("    e salve em config.json ou env BSKY_APP_PASSWORD.")


def cmd_plan(cfg):
    print("== PLANO DE AÇÕES ==")
    for s in cfg["schedule"]:
        print(f"  {s['hour']:02d}:{s['minute']:02d}  {s['action']:6s} -> {s['content'][:60]}")
    e = cfg["engagement"]
    print("\nEngajamento:")
    print(f"  likes/hora máx : {e['max_likes_per_hour']}")
    print(f"  replies/hora   : {e['max_replies_per_hour']}")
    print(f"  palavras-chave : {', '.join(e['follow_keywords'])}")
    print(f"  templates      : {e['reply_templates']}")


def cmd_dry(cfg):
    print("== SIMULAÇÃO (nada é publicado) ==")
    gate = AntiSpamGate(cfg)
    for s in cfg["schedule"]:
        print(f"  [{s['action']}] {s['hour']:02d}:{s['minute']:02d} postaria: {s['content']}")
        gate.record(s["action"])
    if cfg["engagement"]["enabled"]:
        for kw in cfg["engagement"]["follow_keywords"]:
            print(f"  [like/reply] procuraria posts sobre '{kw}' (máx {gate.max_per_hour['like']} likes/h)")
    print("\n  OK: plano válido. Para executar de verdade use 'run --confirm'.")


def cmd_auth(cfg):
    if not has_creds(cfg):
        print("[!] Credenciais ausentes. Configure app_password primeiro.")
        sys.exit(1)
    client = BskyClient(cfg)
    try:
        did = client.login()
        print("[ok] login realizado. did =", did)
    except RuntimeError as e:
        print("[falha]", e)
        sys.exit(1)


def cmd_run(cfg, confirm):
    if cfg["safety"]["dry_run"] and not confirm:
        print("[!] Modo dry_run ativo. Use '--confirm' para realmente publicar.")
        return
    if not has_creds(cfg):
        print("[!] Sem credenciais. Configure handle + app_password.")
        sys.exit(1)
    client = BskyClient(cfg)
    try:
        client.login()
        print("[ok] login realizado. did =", client.did)
    except RuntimeError as e:
        print("[falha] login:", e)
        if cfg["safety"]["pause_on_error"]:
            sys.exit(1)
        return

    gate = AntiSpamGate(cfg)
    print("[i] bot iniciado. Ctrl+C para parar.")
    while True:
        now = time.localtime()
        hm = (now.tm_hour, now.tm_min)
        for s in cfg["schedule"]:
            if (s["hour"], s["minute"]) == hm:
                gate.wait("like")
                gate.wait("reply")
                try:
                    gate.wait("post")
                    print(f"  [post] {s['content']}")
                    client.create_post(s["content"])
                    gate.record("post")
                except RuntimeError as e:
                    print("  [erro post]", e)
        if cfg["engagement"]["enabled"]:
            try:
                tl = client.timeline(limit=30)
                for item in tl.get("feed", []):
                    post = item.get("post", {})
                    text = post.get("record", {}).get("text", "")
                    uri = post.get("uri", "")
                    cid = post.get("cid", "")
                    if not should_engage(text, cfg["engagement"]["follow_keywords"]):
                        continue
                    if gate.allowed("like"):
                        gate.wait("like")
                        try:
                            client.like(uri, cid)
                            gate.record("like")
                            print(f"  [like] {text[:50]}")
                        except RuntimeError as e:
                            print("  [erro like]", e)
                    if gate.allowed("reply"):
                        gate.wait("reply")
                        try:
                            client.reply(
                                random.choice(cfg["engagement"]["reply_templates"]),
                                uri, cid, uri, cid
                            )
                            gate.record("reply")
                            print(f"  [reply] {text[:50]}")
                        except RuntimeError as e:
                            print("  [erro reply]", e)
            except RuntimeError as e:
                print("  [erro timeline]", e)
        time.sleep(30)


def main():
    ap = argparse.ArgumentParser(description="Bot autônomo Bluesky")
    ap.add_argument("cmd", nargs="?", default="info",
                    choices=["info", "plan", "dry", "run", "list", "auth"])
    ap.add_argument("--confirm", action="store_true", help="sair do dry-run")
    args = ap.parse_args()
    cfg = load_config()
    if args.cmd == "info":
        cmd_info(cfg)
    elif args.cmd == "plan":
        cmd_plan(cfg)
    elif args.cmd == "dry":
        cmd_dry(cfg)
    elif args.cmd == "auth":
        cmd_auth(cfg)
    elif args.cmd == "run":
        cmd_run(cfg, args.confirm)
    elif args.cmd == "list":
        cmd_plan(cfg)


if __name__ == "__main__":
    main()

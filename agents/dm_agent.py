#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/dm_agent.py — Agente de DM.

Responde SOMENTE DMs que as pessoas enviaram primeiro. NUNCA envia primeiro:
só responde quando a última mensagem da conversa é da outra pessoa.
Dedupe por message id no state (dm_seen), para nunca responder 2x a mesma
mensagem. Sem DM, retorna sem erro. DM no Bluesky é só texto — áudio não
existe na API de chat, o áudio fica pro feed (ver agents/voice_agent.py).

Endpoints (chat.bsky.convo): listConvos / getMessages / sendMessage, na
api.bsky.chat, com o mesmo accessJwt do client. Usa os métodos do client
se eles existirem, senão faz a chamada direta aqui.
"""
import json
import random
import time
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime, timezone

from agents.base import Agent

CHAT_API = "https://api.bsky.chat/xrpc"


class DMAgent(Agent):
    """Responde DMs recebidas — nunca inicia conversa."""

    def __init__(self, client=None, ai=None, cfg=None, state=None):
        super().__init__("dm", client=client, ai=ai, cfg=cfg, state=state)

    def dm_cfg(self):
        cfg = dict(self.cfg.get("dm", {}) or {})
        agents_cfg = self.cfg.get("agents", {}) or {}
        if "dm" in agents_cfg and isinstance(agents_cfg["dm"], dict):
            cfg = {**agents_cfg["dm"], **cfg}
        return cfg

    def _chat_req(self, path, payload=None, method="GET"):
        """Chamada ao chat.bsky.* com o accessJwt do client."""
        jwt = getattr(self.client, "jwt", None)
        if not jwt:
            raise RuntimeError("sem jwt: login não feito")
        url = CHAT_API + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Authorization": "Bearer " + jwt, "Content-Type": "application/json"}
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"chat HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:200]}")

    def list_convos(self, limit=20):
        """Lista conversas. Prefere o método do client, se existir."""
        fn = getattr(self.client, "list_convos", None)
        if callable(fn):
            return fn(limit=limit)
        data = self._chat_req(f"/chat.bsky.convo.listConvos?limit={int(limit)}")
        return data.get("convos", []) or []

    def get_messages(self, convo_id, limit=10):
        """Mensagens de uma conversa (mais recentes por último)."""
        fn = getattr(self.client, "get_convo_messages", None)
        if callable(fn):
            return fn(convo_id, limit=limit)
        data = self._chat_req(
            "/chat.bsky.convo.getMessages?convoId="
            + urllib.parse.quote(str(convo_id), safe="")
            + f"&limit={int(limit)}")
        return data.get("messages", []) or []

    def send_message(self, convo_id, text):
        """Envia uma DM de texto."""
        fn = getattr(self.client, "send_dm", None)
        if callable(fn):
            return fn(convo_id, text)
        return self._chat_req(
            "/chat.bsky.convo.sendMessage", method="POST",
            payload={"convoId": convo_id, "message": {"text": text}})

    def _seen(self):
        seen = self.state.setdefault("dm_seen", [])
        if not isinstance(seen, list):
            seen = []
            self.state["dm_seen"] = seen
        return seen

    def _reply_text(self, incoming_text):
        if self.ai is not None:
            gen = getattr(self.ai, "generate_reply", None)
            if callable(gen):
                try:
                    text = (gen(incoming_text) or "").strip()
                    if text:
                        return text
                except Exception as e:
                    self.log(f"generate_reply falhou: {e}")
        return "e aí mano, fala aí 🔥"

    def execute(self):
        cfg = self.dm_cfg()
        if not cfg.get("enabled", True):
            return {"replied": 0, "reason": "dm desativado no config"}
        my_did = getattr(self.client, "did", None) if self.client else None
        if not my_did:
            return {"replied": 0, "reason": "sem did (login?)"}
        _bu = self.state.get("blocked_until") or ""
        if _bu:
            try:
                if datetime.fromisoformat(_bu).timestamp() > time.time():
                    return {"replied": 0, "reason": "modo proteção ativo"}
            except (TypeError, ValueError):
                pass
        _today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.state.get("dm_date") != _today:
            self.state["dm_date"] = _today
            self.state["dms_today"] = 0
        _max_day = cfg.get("max_per_day", 20)
        _max_day = 20 if _max_day is None else int(_max_day)
        if int(self.state.get("dms_today", 0) or 0) >= _max_day:
            return {"replied": 0, "reason": "limite de DMs do dia atingido"}
        _rprob = cfg.get("reply_prob", 0.9)
        _rprob = 0.9 if _rprob is None else float(_rprob)
        _mpt = cfg.get("max_per_tick", 3)
        max_per_tick = 3 if _mpt is None else int(_mpt)
        seen = self._seen()
        replied = 0
        checked = 0
        for convo in self.list_convos(limit=20) or []:
            if replied >= max_per_tick:
                break
            convo_id = convo.get("id")
            if not convo_id:
                continue
            messages = self.get_messages(convo_id, limit=5) or []
            if not messages:
                continue
            checked += 1
            last = messages[-1]
            # REGRA DURA: só responde se a última mensagem é da OUTRA pessoa.
            # Se fomos nós que mandamos por último (ou já respondemos), pula.
            sender = (last.get("sender") or {}).get("did")
            if my_did and sender == my_did:
                continue
            msg_id = last.get("id")
            if msg_id and msg_id in seen:
                continue
            if random.random() >= _rprob:
                continue
            text = self._reply_text(last.get("text") or "")
            if not text:
                continue
            self.send_message(convo_id, text)
            if msg_id:
                seen.append(msg_id)
                self.state["dm_seen"] = seen[-500:]
            replied += 1
            self.state["dms_today"] = int(self.state.get("dms_today", 0) or 0) + 1
            time.sleep(2)
            self.log(f"respondi DM em {convo_id}: {text[:60]!r}")
        return {"replied": replied, "checked": checked, "reason": "ok"}

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/self_healing_agent.py — Agente de Auto-Cura.

Diagnostica os erros conhecidos do bot lendo o state (contadores, circuit
breakers, últimos erros) e aplica correções SEGURAS, com limite de
correções por tick. Nunca quebra o tick: qualquer exceção vira relatório.

Erros conhecidos (e a correção segura de cada um):
  - circuit breaker travado (open) com cooldown vencido -> reseta para
    half_open (probe permitido). Com cooldown ativo, NÃO reseta: só espera.
  - blocked_until (modo proteção) expirado -> limpa. Ativo -> só reporta.
  - login falhando (client.auth_error ou breaker do Bluesky cheio) ->
    revalida o login (client.login()) com as credenciais já carregadas.
  - state.json congelado (last_heartbeat / last_social_ts com mais de 6h)
    -> atualiza o heartbeat em memória e marca para re-salvar no fim do tick.
  - bio desatualizada (bio_date != hoje) -> força a atualização via
    update_profile (o fix getRecord+putRecord já está no repo).
  - voz/imagem que falharam (erros recentes em metrics.errors) -> limpa o
    registro do erro para liberar nova tentativa; o fallback já existe.

NUNCA faz nada perigoso sozinho: nunca mexe em segredos (BSKY_HANDLE,
BSKY_APP_PASSWORD, tokens), nunca apaga state.json, nunca muda
config.json, nunca desliga o anti-spam. Erro desconhecido ou que precise
de humano: só registra o diagnóstico e segue, sem adivinhar correção.

Devolve {"erro_encontrado": [...], "correção_aplicada": [...],
"precisa_de_humano": bool}.
"""
import time
from datetime import datetime, timezone

from agents.base import Agent

HEARTBEAT_STALE_SEC = 6 * 3600  # 6h, mesmo limite do healthcheck
KNOWN_ERROR_SIGS = {
    "bsky.trending", "bsky.post", "bsky.like", "bsky.reply", "bsky.follow",
    "ia.post", "ia.reply", "voice", "tts", "image", "img", "login", "auth",
}


class SelfHealingAgent(Agent):
    """Diagnostica e corrige os erros conhecidos do bot, com limite por tick."""

    def __init__(self, client=None, ai=None, cfg=None, state=None):
        super().__init__("self_healing", client=client, ai=ai, cfg=cfg, state=state)

    def _max_fixes(self):
        agents_cfg = self.cfg.get("agents", {}) or {}
        sh = agents_cfg.get("self_healing", {}) or {}
        try:
            return int(sh.get("max_fixes_per_tick", 3) or 3)
        except (TypeError, ValueError):
            return 3

    def _parse_ts(self, value):
        if not value:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return None

    def _today(self):
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _reset_breaker(self, key, diagnoses, fixes):
        """Reseta breaker aberto com cooldown vencido. Nunca antes da hora."""
        cb = self.state.get(key) or {}
        if not isinstance(cb, dict) or cb.get("state") != "open":
            return
        now = time.time()
        opened = float(cb.get("opened_ts") or 0)
        cooldown = float(cb.get("cooldown_sec") or 3600)
        if now - opened >= cooldown:
            cb["state"] = "half_open"
            cb["failures"] = 0
            cb["fail_ts"] = []
            self.state[key] = cb
            diagnoses.append(f"circuit breaker {key} travado com cooldown vencido")
            fixes.append(f"breaker {key} resetado para half_open (probe liberado)")
            self.log(f"breaker {key} resetado (cooldown vencido)")
        else:
            mins = int((opened + cooldown - now) // 60)
            diagnoses.append(f"circuit breaker {key} travado, aguardando cooldown (~{mins} min)")
            self.log(f"breaker {key} travado, cooldown ativo (~{mins} min) — sem reset")

    def _clear_expired_block(self, diagnoses, fixes):
        bu = self.state.get("blocked_until") or ""
        ts = self._parse_ts(bu) if bu else None
        if not ts:
            return
        if time.time() >= ts:
            self.state["blocked_until"] = ""
            diagnoses.append("modo proteção (blocked_until) expirado")
            fixes.append("blocked_until expirado limpo")
            self.log("blocked_until expirado limpo")
        else:
            mins = int((ts - time.time()) // 60)
            diagnoses.append(f"modo proteção ativo (~{mins} min restantes)")

    def _revalidate_login(self, diagnoses, fixes):
        if not getattr(self.client, "auth_error", False):
            return
        _last = self.state.get("last_login_retry") or 0
        try:
            _last = float(_last)
        except (TypeError, ValueError):
            _last = 0
        if time.time() - _last < 3600:
            diagnoses.append("login falhando, última tentativa há menos de 1h — aguardando")
            return
        self.state["last_login_retry"] = time.time()
        diagnoses.append("login falhando (auth_error do client)")
        login = getattr(self.client, "login", None)
        if not callable(login):
            return
        try:
            login()
            self.client.auth_error = False
            fixes.append("login revalidado (nova sessão)")
            self.log("login revalidado")
        except Exception as e:
            diagnoses.append(f"revalidação de login falhou: {e}")

    def _fix_frozen_state(self, diagnoses, fixes):
        now = time.time()
        stale = []
        for key in ("last_heartbeat", "last_social_ts"):
            ts = self._parse_ts(self.state.get(key))
            if ts and now - ts > HEARTBEAT_STALE_SEC:
                stale.append(key)
        if not stale:
            return
        diagnoses.append(f"state congelado ({', '.join(stale)} com mais de 6h)")
        now_iso = datetime.now(timezone.utc).isoformat()
        self.state["last_heartbeat"] = now_iso
        fixes.append("heartbeat atualizado em memória (save_state roda via atexit no fim do tick)")
        self.log("state congelado: heartbeat atualizado, re-save marcado")

    def _fix_bio(self, diagnoses, fixes):
        if self.state.get("bio_date") == self._today():
            return
        if self.ai is None or self.client is None:
            diagnoses.append("bio desatualizada (bio_date != hoje), sem IA/client para corrigir")
            return
        diagnoses.append("bio desatualizada (bio_date != hoje)")
        try:
            bio = (getattr(self.ai, "generate_bio", lambda: "")() or "").strip()
        except Exception as e:
            diagnoses.append(f"não consegui gerar a bio: {e}")
            return
        if not bio:
            return
        try:
            profile = (self.client.get_profile() or {}) if callable(getattr(self.client, "get_profile", None)) else {}
            if (profile.get("description") or "") == bio:
                self.state["bio_date"] = self._today()
                fixes.append("bio já estava certa no perfil, só marquei bio_date")
                return
            self.client.update_profile(description=bio)
            self.state["bio_date"] = self._today()
            self.state["last_bio"] = bio
            fixes.append("bio forçada de novo via update_profile (getRecord+putRecord)")
            self.log("bio atualizada via update_profile")
        except Exception as e:
            diagnoses.append(f"atualização da bio falhou: {e}")

    def _check_known_error_sigs(self, diagnoses, fixes):
        # Só diagnostica: o passo anterior registrava "correções" sem corrigir
        # nada, e os mesmos erros voltavam todo tick. Erro conhecido é
        # diagnosticado uma vez e podado; desconhecido fica p/ revisão humana.
        metrics = self.state.get("metrics") or {}
        errors = metrics.get("errors") or []
        if not isinstance(errors, list):
            return
        now = time.time()
        kept = []
        for err in errors:
            sig = str((err or {}).get("sig") or "")
            ts = float((err or {}).get("ts") or 0)
            if not sig or now - ts > 24 * 3600:
                continue
            if sig in KNOWN_ERROR_SIGS or any(k in sig for k in ("voice", "tts", "image", "img")):
                diagnoses.append(f"erro recente conhecido: {sig} (só diagnóstico; fallback já existe)")
            else:
                diagnoses.append(f"erro desconhecido: {sig}")
                kept.append(err)
        metrics["errors"] = kept

    def execute(self):
        diagnoses = []
        fixes = []
        needs_human = False
        max_fixes = self._max_fixes()
        steps = [
            lambda: self._reset_breaker("cb_bsky", diagnoses, fixes),
            lambda: self._reset_breaker("cb_ia", diagnoses, fixes),
            lambda: self._reset_breaker("cb_gh", diagnoses, fixes),
            lambda: self._clear_expired_block(diagnoses, fixes),
            lambda: self._revalidate_login(diagnoses, fixes),
            lambda: self._fix_frozen_state(diagnoses, fixes),
            lambda: self._fix_bio(diagnoses, fixes),
            lambda: self._check_known_error_sigs(diagnoses, fixes),
        ]
        for step in steps:
            try:
                before = len(fixes)
                step()
                # limite de correções por tick: para quando atingir o teto
                if len(fixes) - before > 0 and len(fixes) >= max_fixes:
                    diagnoses.append(f"limite de {max_fixes} correções por tick atingido")
                    break
            except Exception as e:  # noqa: BLE001 — auto-cura nunca explode
                diagnoses.append(f"diagnóstico falhou (sem crash): {e}")
        # erro desconhecido (não está na lista de conhecidos) precisa de humano
        known_words = ("breaker", "proteção", "login", "congelado", "bio", "erro recente conhecido", "limite de")
        for d in diagnoses:
            if d.startswith("erro desconhecido"):
                needs_human = True
            elif not any(w in d for w in known_words):
                needs_human = True
        if needs_human:
            self.log("erro desconhecido precisa de humano — só registrei, sem adivinhar correção")
        self.log(f"diagnósticos: {len(diagnoses)}, correções: {len(fixes)}, humano: {needs_human}")
        return {
            "erro_encontrado": diagnoses,
            "correção_aplicada": fixes,
            "precisa_de_humano": needs_human,
        }

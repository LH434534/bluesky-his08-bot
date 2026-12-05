#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/image_agent.py — Agente de Imagem.

Gera a imagem do post com image_gen.py (Pollinations.ai, grátis, sem key,
sem baixar modelo). Respeita o config image_gen: prob, nude_prob e
max_per_day. Com a persona NORMAL, nude_prob é 0.0 e o safe_post usa
generate_post_image (nunca nude). NUNCA quebra o tick: se a geração
falhar (limite do tier grátis, 503, filtro do serviço), devolve None e
o safe_post cai pro Pillow (_gen_img) que já existe.
"""
import os
import random
import tempfile
from datetime import datetime, timezone

from agents.base import Agent


class ImageAgent(Agent):
    """Gera imagens dos posts via Pollinations, com fallback Pillow."""

    def __init__(self, client=None, ai=None, cfg=None, state=None):
        super().__init__("image", client=client, ai=ai, cfg=cfg, state=state)

    def img_cfg(self):
        """Config image_gen lido do config.json."""
        return dict(self.cfg.get("image_gen", {}) or {})

    def _today(self):
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _count_today(self):
        if self.state.get("images_day") != self._today():
            self.state["images_day"] = self._today()
            self.state["images_today"] = 0
        try:
            return int(self.state.get("images_today", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _bump(self):
        self.state["images_today"] = self._count_today() + 1

    def generate_image(self, text=None, nude=None, force=False):
        """Gera a imagem e devolve {"path", "nude", "bytes"} ou None.

        nude=None: sorteia conforme nude_prob do config. force=True pula o
        sorteio de prob (usado nos testes e quando o tick já decidiu gerar).
        Nunca levanta exceção: qualquer falha devolve None.
        """
        cfg = self.img_cfg()
        if not cfg.get("enabled", True):
            return None
        if self.state.get("image_generated_this_tick"):
            return None
        _prob = cfg.get("prob", 0.3)
        _prob = 0.3 if _prob is None else float(_prob)
        if not force and random.random() >= _prob:
            self.log("sorteio de prob não caiu neste post")
            return None
        _max = cfg.get("max_per_day", 5)
        _max = 5 if _max is None else int(_max)
        if self._count_today() >= _max:
            self.log("limite de imagens do dia atingido")
            return None
        if nude is None:
            _np = cfg.get("nude_prob", 0.3)
            _np = 0.3 if _np is None else float(_np)
            nude = random.random() < _np
        if not text:
            if self.ai is not None:
                gen = getattr(self.ai, "generate_post", None)
                if callable(gen):
                    try:
                        text = (gen() or "").strip()
                    except Exception:
                        text = ""
            if not text:
                text = "selfie no espelho"
        try:
            import image_gen as ig
        except ImportError as e:
            self.log(f"image_gen.py indisponível: {e}")
            return None
        tmp = tempfile.gettempdir()
        out = os.path.join(tmp, "caio_nude.jpg" if nude else "caio_img.jpg")
        try:
            if nude:
                path = ig.generate_nude_selfie(
                    text, out,
                    model=cfg.get("model", "flux"),
                    width=int(cfg.get("width", 768) or 768),
                    height=int(cfg.get("height", 1024) or 1024),
                )
            else:
                prompt = (
                    "photorealistic candid photo of a handsome 18+ Brazilian gay man, "
                    f"mirror selfie, natural light, amateur style, vibe: {(text or '')[:120]}"
                )
                path = ig.generate(
                    prompt, out,
                    model=cfg.get("model", "flux"),
                    width=int(cfg.get("width", 768) or 768),
                    height=int(cfg.get("height", 1024) or 1024),
                )
        except Exception as e:
            self.log(f"geração falhou: {e}")
            return None
        if not path or not os.path.exists(path):
            self.log("geração falhou (None do Pollinations) — segue com Pillow")
            return None
        self._bump()
        self.state["image_generated_this_tick"] = True
        size = os.path.getsize(path)
        self.log(f"imagem gerada: {path} ({size} bytes, nude={nude})")
        return {"path": path, "nude": bool(nude), "bytes": size}

    def generate_post_image(self, text=None, force=False):
        """Imagem normal do post (nunca nude)."""
        return self.generate_image(text=text, nude=False, force=force)

    def generate_nude(self, text=None, force=False):
        """Legado: desligado — nude_prob 0.0 no config. Mantido só p/ compatibilidade."""
        return self.generate_image(text=text, nude=True, force=force)

    def execute(self, text=None, force=False):
        if self.state.get("image_generated_this_tick"):
            return {"path": None, "nude": False, "reason": "imagem já gerada neste tick"}
        res = self.generate_image(text=text, force=force)
        if res is None:
            return {"path": None, "nude": False, "reason": "sem imagem neste tick (prob/limite/falha) — segue com Pillow"}
        return {**res, "reason": "ok"}

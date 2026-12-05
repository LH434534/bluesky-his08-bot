#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/voice_agent.py — Agente de Voz.

Gera áudio com tts.py (Edge-TTS pt-BR-AntonioNeural, fallback gTTS) e
converte para vídeo mp4 com ffmpeg, para postar no feed. Bluesky não tem
post de áudio — o áudio vai como vídeo com capa estática. DM não aceita
áudio, só texto, então a voz é só pro feed.

Ele só GERA os arquivos (mp3 + mp4) — quem posta é o tick (safe_post).
Se o tts/ffmpeg não estiver disponível, retorna erro sem derrubar o tick.
"""
import os
import random
import tempfile

from agents.base import Agent


class VoiceAgent(Agent):
    """Gera áudio (mp3) e vídeo (mp4) do post, na voz do Caio."""

    def __init__(self, client=None, ai=None, cfg=None, state=None):
        super().__init__("voice", client=client, ai=ai, cfg=cfg, state=state)

    def voice_cfg(self):
        return dict(self.cfg.get("voice", {}) or {})

    def _make_cover(self, path, text=""):
        """Capa simples para o vídeo. Devolve o caminho ou None."""
        try:
            from PIL import Image, ImageDraw
            img = Image.new("RGB", (1200, 676), (24, 16, 48))
            draw = ImageDraw.Draw(img)
            draw.text((60, 300), (text or "Caio")[:60], fill=(255, 255, 255))
            img.save(path, "PNG")
            return path
        except Exception as e:
            self.log(f"sem capa (Pillow indisponível?): {e}")
            return None

    def execute(self, text=None, force=False):
        cfg = self.voice_cfg()
        if not cfg.get("enabled", True):
            return {"audio": None, "video": None, "reason": "voz desativada no config"}
        _vmax = cfg.get("max_per_day", 5)
        _vmax = 5 if _vmax is None else int(_vmax)
        if int(self.state.get("voice_today", 0) or 0) >= _vmax:
            return {"audio": None, "video": None, "reason": "limite de voz do dia atingido"}
        _prob = cfg.get("prob", 0.3)
        _prob = 0.3 if _prob is None else float(_prob)
        if not force and random.random() >= _prob:
            return {"audio": None, "video": None, "reason": "sorteio de voz não caiu neste tick"}
        if not text:
            if self.ai is not None:
                gen = getattr(self.ai, "generate_post", None)
                if callable(gen):
                    text = (gen() or "").strip()
            if not text:
                return {"audio": None, "video": None, "reason": "sem texto para falar"}
        try:
            import tts as tts_mod
        except ImportError as e:
            return {"audio": None, "video": None, "reason": f"tts.py indisponível: {e}"}
        tmp = tempfile.gettempdir()
        mp3 = os.path.join(tmp, "caio_voice.mp3")
        mp4 = os.path.join(tmp, "caio_voice.mp4")
        try:
            tts_mod.synthesize(
                text, mp3,
                voice=cfg.get("voice", "pt-BR-AntonioNeural"),
                rate=cfg.get("rate", "+5%"),
                pitch=cfg.get("pitch", "+0Hz"),
            )
        except Exception as e:
            return {"audio": None, "video": None, "reason": f"synthesize falhou: {e}"}
        cover = self._make_cover(os.path.join(tmp, "caio_cover.png"), text)
        video = None
        if cover:
            try:
                video = tts_mod.audio_to_video(mp3, cover, mp4)
            except Exception as e:
                self.log(f"audio_to_video falhou: {e}")
        if video is None:
            # Falha honesta: sem vídeo, o run() marca ok=False em vez de
            # fingir sucesso com video None (o coordenador imprimia 7/7 ok).
            raise RuntimeError("vídeo não gerado (ffmpeg ausente ou falhou)")
        self.log(f"áudio gerado: {mp3} ({os.path.getsize(mp3)} bytes), vídeo: {video}")
        return {"audio": mp3, "video": video, "text": text, "reason": "ok"}

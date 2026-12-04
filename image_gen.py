#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""image_gen.py — gerador de imagem GRÁTIS pro bot Caio, sem API key, sem baixar modelo.

Provedor: Pollinations.ai (https://image.pollinations.ai/prompt/...).
  Grátis, sem cadastro, sem key: é só um GET e volta os bytes da imagem.
  Modelo padrão: flux (quando o tier grátis anônimo serve outro modelo, ele
  cai pro que estiver liberado — o código não trava nisso, só passa `model`).
  Limites do tier grátis (observados 2026-12-04): ~1 imagem a cada 45s por IP,
  e 503 quando o serviço está no limite — por isso tem retry com backoff e
  o bot SEMPRE cai pro Pillow (_gen_img) se a geração falhar. Nunca quebra o tick.

  GPT-2 é modelo de TEXTO, não gera imagem — por isso o gerador de imagem é
  o Pollinations (modelo de difusão), e não GPT-2.

O bot usa isso pra gerar as imagens dos próprios posts — inclusive os nudes
dele (persona adulta, 18+): generate_nude_selfie() monta o prompt a partir
do texto do post. O filtro do próprio Pollinations decide o que ele aceita
gerar; se ele recusar, a função devolve None e o post segue com a imagem
Pillow normal. O post com nude vai com label de conteúdo adulto no Bluesky.

Uso:
  python3 image_gen.py "um cara tirando selfie no espelho da academia"
  from image_gen import generate, generate_nude_selfie
  path = generate("texto do prompt", "/tmp/caio_img.jpg")
"""
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://image.pollinations.ai/prompt"
DEFAULT_MODEL = "flux"
DEFAULT_WIDTH = 768
DEFAULT_HEIGHT = 1024
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) bsky-caio-bot"


def build_url(prompt, model=DEFAULT_MODEL, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT, seed=None, nologo=True):
    if seed is None:
        seed = random.randint(1, 999999)
    q = urllib.parse.urlencode({
        "model": model,
        "width": width,
        "height": height,
        "seed": seed,
        "nologo": "true" if nologo else "false",
    })
    return f"{BASE_URL}/{urllib.parse.quote(prompt)}?{q}"


def generate(prompt, out_path, model=DEFAULT_MODEL, width=DEFAULT_WIDTH,
             height=DEFAULT_HEIGHT, seed=None, retries=3, timeout=90):
    """Gera a imagem e salva em out_path. Retorna out_path ou None se falhar."""
    prompt = (prompt or "").strip()
    if not prompt:
        return None
    url = build_url(prompt, model=model, width=width, height=height, seed=seed)
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if len(data) < 5000:
                # erro do serviço vem como JSON pequeno, não imagem
                try:
                    err = json.loads(data.decode("utf-8", "ignore"))
                    last_err = f"pollinations: {err}"
                except Exception:
                    last_err = "pollinations: resposta muito pequena"
                raise RuntimeError(last_err)
            with open(out_path, "wb") as f:
                f.write(data)
            return out_path
        except Exception as e:
            last_err = e
            # 429/402/503 = limite do tier grátis; espera e tenta de novo
            time.sleep(15 * (attempt + 1))
    print("[image_gen] falhou:", last_err)
    return None


def nude_prompt(post_text):
    """Monta o prompt do nude do Caio a partir do texto do post.
    Persona adulta 18+, selfie no espelho, estilo candid brasileiro."""
    base = ("photorealistic mirror selfie of a handsome 18+ Brazilian gay man, "
            "athletic body, naked, explicit nude, candid amateur photo, "
            "bedroom mirror, warm light, raw, unfiltered")
    extra = (post_text or "").strip()
    if extra:
        base += f", vibe: {extra[:120]}"
    return base


def generate_nude_selfie(post_text="", out_path="caio_nude.jpg", **kw):
    """Gera o nude do Caio. Retorna o caminho ou None (filtro do serviço / limite)."""
    return generate(nude_prompt(post_text), out_path, **kw)


if __name__ == "__main__":
    import sys

    text = sys.argv[1] if len(sys.argv) > 1 else "um cara tirando selfie no espelho da academia"
    out = sys.argv[2] if len(sys.argv) > 2 else "caio_img.jpg"
    path = generate(text, out)
    print(f"[image_gen] {'gerado: ' + path if path else 'falhou (ver log)'}")
    if path:
        print(f"[image_gen] {os.path.getsize(path)} bytes")

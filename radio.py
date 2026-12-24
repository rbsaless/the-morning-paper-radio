#!/usr/bin/env python3
"""Rádio em lote: coleta notícias e clima, escreve roteiros (Gemini), gera voz
(Gemini TTS, com reserva Edge TTS) e publica um programa em docs/programas/."""
import asyncio
import hashlib
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

RAIZ = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(RAIZ, "_pub")           # site publicado (branch gh-pages)
FONTE_SITE = os.path.join(RAIZ, "docs")     # index.html, local.html
# memória do rádio, guardada junto do site
ESTADO = os.path.join(SITE, "estado.json")
CFG = json.load(open(os.path.join(RAIZ, "config.json"), encoding="utf-8"))
EDICAO = (os.environ.get("EDICAO") or "manha").strip()
ED = CFG["edicoes"][EDICAO]
NOME = ED["nome"]
ESTILO = CFG["estilo"].replace("{nome}", NOME) + " " + ED.get("tom", "")


def com_nome(t):
    return t.replace("{nome}", NOME)


CHAVE = os.environ.get("GEMINI_API_KEY", "").strip()
MODELOS_TEXTO = [m for m in [os.environ.get("GEMINI_MODEL"), "gemini-flash-lite-latest",
                             "gemini-3.5-flash-lite", "gemini-3.8-flash"] if m]
MODELOS_VOZ = [m for m in [os.environ.get("GEMINI_TTS_MODEL"), "gemini-2.5-flash-preview-tts",
                           "gemini-2.5-pro-preview-tts"] if m]
TAXA = 24000
# segundos entre chamadas do Gemini TTS (respeita o limite por minuto)
PAUSA_TTS = 6
MAX_CHARS_TRECHO = 2200
SEG_TELEGRAM = 3600   # tamanho de cada parte enviada ao Telegram (segundos)
gemini_voz_ligado = True
falhas_gemini_voz = 0


# ---------- utilidades ----------
def limpar(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def http(url, t=30):
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (radio-bot)"})
    with urllib.request.urlopen(req, timeout=t) as r:
        return r.read()


def silencio(seg):
    return b"\x00" * (int(TAXA * seg) * 2)


def hash_titulo(t):
    return hashlib.md5(re.sub(r"\W+", " ", t.lower()).strip()[:120].encode()).hexdigest()[:16]


def data_item(txt):
    if not txt:
        return None
    try:
        d = parsedate_to_datetime(txt)
    except Exception:
        try:
            d = datetime.fromisoformat(txt.strip().replace("Z", "+00:00"))
        except Exception:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ---------- notícias ----------
def ler_feed(f):
    raiz = ET.fromstring(http(f["url"]))
    itens = []
    for e in raiz.iter():
        if e.tag.split("}")[-1] not in ("item", "entry"):
            continue

        def pega(*nomes):
            for c in e:
                if c.tag.split("}")[-1] in nomes and (c.text or "").strip():
                    return c.text
            return ""

        titulo = limpar(pega("title"))
        resumo = limpar(pega("encoded") or pega(
            "description", "summary", "content"))[:1500]
        link = ""
        for c in e:
            if c.tag.split("}")[-1] == "link":
                link = (c.text or "").strip() or c.attrib.get("href", "")
                if link:
                    break
        if resumo[:30] == titulo[:30]:
            resumo = ""
        if titulo:
            itens.append({"titulo": titulo, "resumo": resumo, "fonte": f["nome"], "cat": f["cat"],
                          "link": link,
                          "data": data_item(pega("pubDate", "published", "updated", "date")),
                          "h": hash_titulo(titulo)})
    return itens


def coletar():
    corte = datetime.now(timezone.utc) - timedelta(hours=CFG["horas_recentes"])
    pool, vistos_h = [], set()
    for f in CFG["fontes"]:
        try:
            itens = [i for i in ler_feed(
                f) if i["data"] is None or i["data"] >= corte]
        except Exception as e:
            print(f"[aviso] feed {f['nome']}: {e}")
            continue
        itens.sort(key=lambda i: i["data"] or datetime.min.replace(
            tzinfo=timezone.utc), reverse=True)
        n = 0
        for i in itens:
            if i["h"] in vistos_h:
                continue
            vistos_h.add(i["h"])
            pool.append(i)
            n += 1
            if n >= f["max"]:
                break
        print(f"Feed {f['nome']}: {n} itens")
    return pool


def escolher(pool, cats, n, vistos):
    por_fonte = {}
    for i in pool:
        if i["h"] in vistos or (cats and i["cat"] not in cats):
            continue
        por_fonte.setdefault(i["fonte"], []).append(i)
    saida = []
    while len(saida) < n and any(por_fonte.values()):
        for k in list(por_fonte):
            if por_fonte[k] and len(saida) < n:
                saida.append(por_fonte[k].pop(0))
    return saida


def linha_item(i):
    return f"- [{i['fonte']}] {i['titulo']}" + (f". {i['resumo']}" if i["resumo"] else "")


# ---------- clima (Open-Meteo, sem chave) ----------
COD = {0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
       65: "heavy rain", 71: "light snow", 73: "snow", 75: "heavy snow", 80: "rain showers",
       81: "rain showers", 82: "violent rain showers", 95: "thunderstorm",
       96: "thunderstorm with hail", 99: "thunderstorm with hail"}


def clima(c):
    q = urllib.parse.urlencode({
        "latitude": c["lat"], "longitude": c["lon"], "timezone": "auto", "forecast_days": 1,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max"})
    d = json.loads(http("https://api.open-meteo.com/v1/forecast?" + q))
    cur, dia = d["current"], d["daily"]
    return (f"- {c['nome']}: now {cur['temperature_2m']} C (feels like {cur['apparent_temperature']} C), "
            f"{COD.get(cur['weather_code'], 'mixed conditions')}, wind {cur['wind_speed_10m']} km/h; "
            f"today min {dia['temperature_2m_min'][0]} C, max {dia['temperature_2m_max'][0]} C, "
            f"chance of rain {dia['precipitation_probability_max'][0]}%")


# ---------- Gemini ----------
def gemini(modelo, corpo, t=600):
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
        data=json.dumps(corpo).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": CHAVE})
    with urllib.request.urlopen(req, timeout=t) as r:
        return json.load(r)["candidates"][0]["content"]["parts"][0]


def roteiro(b, material, primeiro, ultimo):
    nomes = list(b["vozes"])
    p = (f"{ESTILO}\n\nBLOCK: {b['titulo']}. {b['prompt']}\n"
         f"Target length: about {b['palavras']} words.\n"
         + (f"Speaker: {nomes[0]} only.\n" if len(nomes) == 1
            else f"Speakers: {' and '.join(nomes)}. Both must speak, alternating naturally.\n")
         + (f"The first line must be exactly: {com_nome(b['fala_inicial'])}\n" if b.get(
             "fala_inicial") and primeiro else "")
         + ("This is the final block: end with a short sign-off for the whole program.\n" if ultimo
            else "Do not greet the audience and do not say goodbye; the show continues after this block.\n")
         + "Format STRICTLY as lines starting with '<Name>:' and nothing else.\n\nMATERIAL:\n"
         + "\n".join(material))
    padrao = re.compile(r"^(" + "|".join(map(re.escape, nomes)) + r"):")
    melhor = None
    for m in MODELOS_TEXTO:
        t = None
        for tent in range(3):          # 503 (sobrecarga), 429 e timeout: espera e tenta o mesmo modelo
            try:
                t = gemini(m, {"contents": [{"parts": [{"text": p}]}],
                               "generationConfig": {"temperature": 0.7}})["text"]
                break
            except Exception as e:
                print(f"  [aviso] roteiro {m} (tentativa {tent + 1}): {e}")
                if any(x in str(e) for x in ("503", "429", "timed out")):
                    time.sleep(20 * (tent + 1))
                else:
                    break
        if t:
            linhas = [l.strip().replace("*", "") for l in t.splitlines()]
            linhas = [l for l in linhas if padrao.match(l)]
            if len(linhas) >= 4:
                n = sum(len(l.split()) for l in linhas)
                print(f"  Roteiro {m}: {len(linhas)} falas, {n} palavras (pedido: {b['palavras']})")
                if melhor is None or n > melhor[0]:
                    melhor = (n, linhas)
                if n >= b["palavras"] * 0.6:
                    break
        time.sleep(3)
    return melhor[1] if melhor else None


def partir(linhas):
    trecho, tam = [], 0
    for l in linhas:
        if trecho and tam + len(l) > MAX_CHARS_TRECHO:
            yield trecho
            trecho, tam = [], 0
        trecho.append(l)
        tam += len(l)
    if trecho:
        yield trecho


# ---------- voz ----------
def tts_gemini(trecho, vozes):
    global gemini_voz_ligado, falhas_gemini_voz
    if not gemini_voz_ligado:
        return None
    nomes = list(vozes)
    if len(nomes) == 1:
        cfg = {"voiceConfig": {"prebuiltVoiceConfig": {
            "voiceName": vozes[nomes[0]]["gemini"]}}}
        texto = "Read this as a warm, clear radio presenter:\n" + \
            "\n".join(l.split(":", 1)[1].strip() for l in trecho)
    else:
        cfg = {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": [
            {"speaker": k, "voiceConfig": {
                "prebuiltVoiceConfig": {"voiceName": v["gemini"]}}}
            for k, v in vozes.items()]}}
        texto = "Read this as a lively, friendly radio conversation:\n" + \
            "\n".join(trecho)
    corpo = {"contents": [{"parts": [{"text": texto}]}],
             "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": cfg}}
    import base64
    for m in MODELOS_VOZ:
        for tentativa in range(2):
            try:
                pcm = base64.b64decode(gemini(m, corpo, 300)[
                                       "inlineData"]["data"])
                falhas_gemini_voz = 0
                time.sleep(PAUSA_TTS)
                return pcm
            except Exception as e:
                print(f"  [aviso] voz {m}: {e}")
                if "429" in str(e) and tentativa == 0:
                    time.sleep(30)
                    continue
                break
    falhas_gemini_voz += 1
    if falhas_gemini_voz >= 2:
        gemini_voz_ligado = False
        print("  [aviso] Gemini TTS desligado nesta execução; usando Edge TTS.")
    return None


def tts_edge(trecho, vozes):
    import edge_tts
    pcm = b""
    with tempfile.TemporaryDirectory() as tmp:
        for k, l in enumerate(trecho):
            nome, fala = l.split(":", 1)
            fala = fala.strip()
            if not re.search(r"\w", fala):      # linha sem nada para falar
                continue
            v = vozes.get(nome.strip()) or next(iter(vozes.values()))
            arq = os.path.join(tmp, f"{k}.mp3")
            for tentativa in range(3):
                try:
                    # na última tentativa usa uma voz padrão, caso o nome da voz não exista
                    voz = v["edge"] if tentativa < 2 else "en-US-GuyNeural"
                    asyncio.run(edge_tts.Communicate(fala, voz).save(arq))
                    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", arq, "-f", "s16le",
                                        "-ar", str(TAXA), "-ac", "1", "-"], capture_output=True, check=True)
                    pcm += r.stdout + silencio(0.25)
                    break
                except Exception as e:
                    print(f"  [aviso] edge linha {k + 1}, tentativa {tentativa + 1}: {e}")
                    time.sleep(2 * (tentativa + 1))
    if not pcm:
        raise RuntimeError("edge sem nenhum áudio")
    return pcm


def voz_bloco(linhas, vozes):
    pcm = b""
    for n, trecho in enumerate(partir(linhas), 1):
        dados, origem = tts_gemini(trecho, vozes), "gemini"
        if dados is None:
            try:
                dados, origem = tts_edge(trecho, vozes), "edge"
            except Exception as e:
                print(f"  [aviso] edge: {e}")
                return None
        print(f"  Trecho {n}: {origem}, {len(dados) / TAXA / 2:.0f}s")
        pcm += dados + silencio(0.3)
    return pcm


def para_mp3(pcm, caminho):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(TAXA), "-ac", "1",
                    "-i", "-", "-b:a", "48k", caminho], input=pcm, check=True)


# ---------- música e vinhetas ----------
EXT = (".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac", ".webm")


def artista_de(nome_arquivo):
    """Artista aproximado a partir do nome do arquivo (antes de ' - ', '--' ou espaços duplos)."""
    base = os.path.splitext(os.path.basename(nome_arquivo))[0]
    for sep in (" -- ", " - ", "   ", " --", " -"):
        if sep in base:
            return base.split(sep)[0].strip().lower()
    return " ".join(base.split()[:2]).strip().lower()


def tirar_do_saco(estado, chave, itens, evitar=None):
    """Shuffle bag persistido no estado: cada item toca uma vez por ciclo,
    e um novo ciclo só começa depois de esgotar a lista."""
    sacos = estado.setdefault("sacos", {})
    saco = [x for x in sacos.get(chave, []) if x in itens]
    if not saco:
        saco = list(itens)
        random.shuffle(saco)
        if evitar and len(saco) > 1 and saco[-1] == evitar:
            saco[-1], saco[0] = saco[0], saco[-1]
    item = saco.pop()
    sacos[chave] = saco
    return item


def duracao_total(blocos):
    return sum(b.get("duracao", 0) for b in blocos)


def falta_para_meta(total_seg, meta_min, tolerancia_min):
    """Segundos que faltam para entrar na faixa da meta (0 se já estiver nela ou acima)."""
    if not meta_min:
        return 0
    piso = (meta_min - tolerancia_min) * 60
    return max(0, piso - total_seg)


def sorteia_musica(estado):
    pasta = os.path.join(RAIZ, CFG["musica"]["pasta"])
    if not os.path.isdir(pasta):
        return None
    todas = sorted(f for f in os.listdir(pasta) if f.lower().endswith(EXT))
    if not todas:
        return None
    regra = CFG.get("musica", {}).get("regra_artista", {})
    distancia = regra.get("distancia_minima", 4)
    maximo = regra.get("max_por_edicao", 2)
    recentes_artistas = estado.setdefault("_artistas", [])
    contagem = estado.setdefault("_contagem_artistas", {})

    def aceitavel(f, relaxar=False):
        a = artista_de(f)
        if a in recentes_artistas[-distancia:]:
            return False
        if not relaxar and contagem.get(a, 0) >= maximo:
            return False
        return True

    # tenta tirar do saco respeitando a regra; devolve ao saco o que não servir
    sacos = estado.setdefault("sacos", {})
    saco = [x for x in sacos.get("musicas", []) if x in todas]
    if not saco:
        saco = list(todas)
        random.shuffle(saco)
    escolhida = None
    for relaxar in (False, True):
        for i in range(len(saco) - 1, -1, -1):
            if aceitavel(saco[i], relaxar):
                escolhida = saco.pop(i)
                break
        if escolhida:
            break
    if not escolhida:  # regra impossível com o acervo restante: pega qualquer uma
        escolhida = saco.pop()
    sacos["musicas"] = saco
    recentes = estado.get("musicas", [])
    estado["musicas"] = (recentes + [escolhida])[-len(todas):]
    a = artista_de(escolhida)
    recentes_artistas.append(a)
    contagem[a] = contagem.get(a, 0) + 1
    return os.path.join(pasta, escolhida)


def info_musica(caminho):
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", caminho],
                       capture_output=True, text=True)
    fmt = json.loads(r.stdout or "{}").get("format", {})
    tags = {k.lower(): v for k, v in fmt.get("tags", {}).items()}
    nome = os.path.splitext(os.path.basename(caminho))[0]
    if tags.get("title"):
        nome = f"{tags['artist']} - {tags['title']}" if tags.get(
            "artist") else tags["title"]
    return float(fmt.get("duration") or 0), nome


def montar_faixa(caminho, saida, dur, voz_pcm, limite=None, voz_fim=None):
    """Música com fades e volume nivelado; a vinheta falada entra por cima, abaixando a música."""
    cm = CFG["musica"]
    lim = limite or cm["segundos"]
    T = min(lim, dur) if dur else lim
    fo = cm["fade_saida"]
    musica = (f"atrim=0:{T:.2f},asetpts=PTS-STARTPTS,aresample=44100,aformat=channel_layouts=stereo,"
              f"loudnorm=I=-18:TP=-1.5:LRA=11,aresample=44100,"
              f"afade=t=in:d={cm['fade_entrada']},afade=t=out:st={max(0, T - fo):.2f}:d={fo}")
    if voz_fim:   # vinheta falada no final da música (chamada para a notícia)
        ini = voz_pcm or b""
        seg_ini = len(ini) / TAXA / 2
        seg_fim = len(voz_fim) / TAXA / 2
        # o filtro adiciona 1,5 s de atraso a tudo; a vinheta termina 0,5 s antes do fim
        pos = max(seg_ini + 0.5, T - seg_fim - 0.5 - 1.5)
        voz_pcm = ini + silencio(pos - seg_ini) + voz_fim
    with tempfile.TemporaryDirectory() as tmp:
        if voz_pcm:
            raw = os.path.join(tmp, "voz.raw")
            open(raw, "wb").write(voz_pcm)
            fg = (f"[0:a]adelay=1500|1500,aresample=44100,aformat=channel_layouts=stereo,volume=1.6,apad=whole_dur={T:.2f},asplit=2[v1][v2];"
                  f"[1:a]{musica}[m];"
                  f"[m][v1]sidechaincompress=threshold=0.02:ratio=12:attack=20:release=600[duck];"
                  f"[duck][v2]amix=inputs=2:duration=first:normalize=0[out]")
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(TAXA), "-ac", "1", "-i", raw,
                   "-i", caminho, "-filter_complex", fg, "-map", "[out]"]
        else:
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", caminho, "-filter_complex",
                   f"[0:a]{musica}[out]", "-map", "[out]"]
        subprocess.run(cmd + ["-ar", "44100", "-ac", "2",
                       "-b:a", "96k", saida], check=True)
    return T


def adicionar_musica(estado, pasta, blocos, com_vinheta=True, limite=None, chamar_noticia=False, inserir_antes_de=None):
    caminho = sorteia_musica(estado)
    if not caminho:
        print("  (pasta de músicas vazia ou ausente; sem música neste ponto)")
        return None
    frases = [com_nome(f) for f in CFG.get("vinhetas", [])]
    k = estado.get("vinheta_idx", 0)
    estado["vinheta_idx"] = k + 1
    dur, nome = info_musica(caminho)
    voz = None
    if frases and com_vinheta:
        try:
            voz = tts_edge([f"Station: {frases[k % len(frases)]}"], {
                           "Station": {"edge": CFG["voz_vinheta"]}})
        except Exception as e:
            print(f"  [aviso] vinheta: {e}")
    voz_fim = None
    frases_fim = [com_nome(f) for f in CFG.get("vinhetas_noticia", [])]
    if frases_fim and chamar_noticia:
        kf = estado.get("vinheta_fim_idx", 0)
        estado["vinheta_fim_idx"] = kf + 1
        try:
            voz_fim = tts_edge([f"Station: {frases_fim[kf % len(frases_fim)]}"], {
                               "Station": {"edge": CFG["voz_vinheta"]}})
        except Exception as e:
            print(f"  [aviso] vinheta de notícia: {e}")
    arq = f"{len(blocos) + 1:02d}.mp3"
    for v in ([voz, None] if voz else [None]):
        try:
            T = montar_faixa(caminho, os.path.join(pasta, arq), dur, v, limite, voz_fim)
            bloco = {"titulo": "Music: " + nome, "arquivo": arq,
                     "duracao": round(T), "tipo": "musica"}
            if inserir_antes_de is None:
                blocos.append(bloco)
            else:
                blocos.insert(inserir_antes_de, bloco)
            print(
                f"Música: {nome} ({round(T)}s{', com vinheta' if v else ''})")
            return round(T)
        except subprocess.CalledProcessError as e:
            print(
                f"  [aviso] mixagem {'com' if v else 'sem'} vinheta falhou: {e}")
    return None


# ---------- principal ----------
def sincronizar(origem, destino):
    """Copia só o que mudou e remove do destino o que não existe mais na origem."""
    os.makedirs(destino, exist_ok=True)
    esperados = set()
    for raiz, _, arqs in os.walk(origem):
        rel = os.path.relpath(raiz, origem)
        for a in arqs:
            src = os.path.join(raiz, a)
            dst = os.path.normpath(os.path.join(destino, rel, a))
            esperados.add(dst)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(src):
                shutil.copy2(src, dst)
    for raiz, _, arqs in os.walk(destino):
        for a in arqs:
            p = os.path.normpath(os.path.join(raiz, a))
            if p not in esperados:
                os.remove(p)


def adicionar_pre(estado, b, blocos):
    """Bloco pré-gravado (pregação etc.): sorteia um arquivo da pasta, sem repetir os recentes."""
    pasta = os.path.join(RAIZ, b["pasta"])
    arqs = sorted(f for f in os.listdir(pasta) if f.lower().endswith(
        EXT)) if os.path.isdir(pasta) else []
    if not arqs:
        print(f"  (pasta {b['pasta']} vazia ou ausente; bloco '{b['titulo']}' ignorado)")
        return None
    ultimo = estado.setdefault("pre", {}).get(b["pasta"], [None])[-1]
    f = tirar_do_saco(estado, "pre:" + b["pasta"], arqs, evitar=ultimo)
    estado["pre"][b["pasta"]] = (estado["pre"].get(b["pasta"], []) + [f])[-len(arqs):]
    dur, nome = info_musica(os.path.join(pasta, f))
    blocos.append({"titulo": f"{b['titulo']}: {nome}", "url": urllib.parse.quote(b["pasta"] + "/" + f),
                   "duracao": round(dur), "tipo": "pre"})
    print(f"Pré-gravado [{b['pasta']}]: {f} ({round(dur)}s)")
    return round(dur)


def publicar_estaticos():
    open(os.path.join(SITE, ".nojekyll"), "w").close()
    if os.path.isdir(FONTE_SITE):
        for f in os.listdir(FONTE_SITE):
            p = os.path.join(FONTE_SITE, f)
            if os.path.isfile(p) and f != "programas.json":
                shutil.copy2(p, os.path.join(SITE, f))
    for pasta in CFG.get("publicar_pastas", ["musicas", "pre"]):
        origem, destino = os.path.join(RAIZ, pasta), os.path.join(SITE, pasta)
        if os.path.isdir(origem):
            sincronizar(origem, destino)
        elif os.path.isdir(destino):
            shutil.rmtree(destino)
    pm = CFG["musica"]["pasta"]
    lista = []
    if os.path.isdir(os.path.join(SITE, pm)):
        for f in sorted(os.listdir(os.path.join(SITE, pm))):
            if f.lower().endswith(EXT):
                lista.append({"url": urllib.parse.quote(
                    pm + "/" + f), "titulo": os.path.splitext(f)[0]})
    json.dump({"musicas": lista}, open(os.path.join(SITE, "biblioteca.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    print(f"Biblioteca de músicas (modo reserva): {len(lista)} faixas")


def bom_dia():
    """Material do bloco 'Good morning': data de hoje e contagem para o Ano Novo."""
    from zoneinfo import ZoneInfo
    hoje = datetime.now(ZoneInfo(CFG.get("fuso", "America/Sao_Paulo"))).date()
    ano_novo = date(hoje.year + 1, 1, 1)
    dias = (ano_novo - hoje).days
    txt_dias = f"{dias} day" + ("" if dias == 1 else "s")
    return [f"- Today is {hoje.strftime('%A, %B')} {hoje.day}, {hoje.year}.",
            f"- There are {txt_dias} left until New Year's Day ({ano_novo.strftime('%B')} 1, {ano_novo.year})."]


def texto_materia(url, limite=3500):
    try:
        pg = http(url, 20).decode("utf-8", "ignore")
        pg = re.sub(
            r"(?is)<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", pg)
        paras = [limpar(p) for p in re.findall(r"(?is)<p[^>]*>(.*?)</p>", pg)]
        return " ".join(p for p in paras if len(p) > 60)[:limite]
    except Exception:
        return ""


def enviar_telegram(pid, blocos, pasta):
    """Junta o programa, divide em partes de 60 min (64 kbps, mono) e envia ao canal do Telegram.
    Precisa dos segredos TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID; sem eles, não faz nada."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("Telegram: sem token ou canal configurado; envio ignorado.")
        return
    try:
        with tempfile.TemporaryDirectory() as tmp:
            lista = os.path.join(tmp, "lista.txt")
            n = 0
            with open(lista, "w", encoding="utf-8") as f:
                for b in blocos:
                    if "arquivo" in b:
                        p = os.path.join(pasta, b["arquivo"])
                    else:
                        p = os.path.join(SITE, urllib.parse.unquote(b["url"]))
                    if not os.path.exists(p):
                        continue
                    n += 1
                    norm = os.path.join(tmp, f"n{n:03d}.mp3")
                    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", p, "-vn", "-ac", "1",
                                    "-ar", "44100", "-b:a", "64k", norm], check=True)
                    f.write(f"file '{norm}'\n")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lista,
                            "-c", "copy", "-f", "segment", "-segment_time", str(SEG_TELEGRAM),
                            "-reset_timestamps", "1", os.path.join(tmp, "parte_%02d.mp3")], check=True)
            partes = sorted(x for x in os.listdir(tmp) if x.startswith("parte_"))
            data = f"{pid[6:8]}/{pid[4:6]}/{pid[:4]}"
            for k, nome in enumerate(partes, 1):
                r = subprocess.run(
                    ["curl", "-s", "--max-time", "900", "-F", f"chat_id={chat}",
                     "-F", f"audio=@{os.path.join(tmp, nome)}",
                     "-F", f"title={NOME} - {data} ({k}/{len(partes)})", "-F", f"performer={NOME}",
                     f"https://api.telegram.org/bot{token}/sendAudio"],
                    capture_output=True, text=True)
                try:
                    resp = json.loads(r.stdout or "{}")
                except Exception:
                    resp = {}
                if resp.get("ok"):
                    print(f"Telegram: parte {k}/{len(partes)} enviada.")
                else:
                    print(f"  [aviso] Telegram parte {k}: {resp.get('description') or r.stdout[:200] or r.stderr[:200]}")
    except Exception as e:
        print(f"  [aviso] Telegram: {e}")


def main():
    if not CHAVE:
        sys.exit("GEMINI_API_KEY ausente.")
    os.makedirs(SITE, exist_ok=True)
    estado = json.load(open(ESTADO)) if os.path.exists(ESTADO) else {}
    agora = datetime.now(timezone.utc)
    corte = (agora - timedelta(hours=72)).isoformat()
    vistos = {h: t for h, t in estado.get("vistos", {}).items() if t >= corte}
    idx_clima = estado.get("clima_idx", 0)
    cidades = CFG["cidades"]
    print(f"Edição: {NOME} ({EDICAO})")

    pool = coletar()
    pid = agora.strftime("%Y%m%d-%H%M") + "-" + EDICAO
    pasta = os.path.join(SITE, "programas", pid)
    os.makedirs(pasta, exist_ok=True)
    blocos, roteiros, titulos_bloco1 = [], [], []
    abriu = False
    noticias_ok = False

    grade = ED.get("inicio", []) + (ED.get("grade") or CFG["grade"])
    for n, b in enumerate(grade, 1):
        print(f"Bloco {n}/{len(grade)}: {b['titulo']}")
        if b["tipo"] == "pre":
            adicionar_pre(estado, b, blocos)
            continue
        if b["tipo"] == "musicas":      # sequência de músicas, uma atrás da outra
            for k in range(b["n"]):
                adicionar_musica(estado, pasta, blocos, b.get(
                    "vinheta", False), b.get("segundos"),
                    chamar_noticia=bool(b.get("vinheta_fim")) and k == b["n"] - 1)
            continue
        usados = []
        if b["tipo"] == "bomdia":
            material = bom_dia()
        elif b["tipo"] == "intervalo":
            # Intervalo comercial: propaganda da própria rádio + chamadas.
            # O material (ex.: jogos de Natal) vem do config.json, junto da
            # data de hoje, para o roteiro não anunciar evento já passado.
            material = bom_dia() + list(b.get("material", []))
        elif b["tipo"] == "clima":
            material = []
            for _ in range(b["n_cidades"]):
                c = cidades[idx_clima % len(cidades)]
                idx_clima += 1
                try:
                    material.append(clima(c))
                except Exception as e:
                    print(f"  [aviso] clima {c['nome']}: {e}")
        elif b["tipo"] == "resumo":
            material = [f"- {t}" for t in random.sample(titulos_bloco1, min(b["n_itens"], len(titulos_bloco1)))]
        else:
            if ED.get("nota_noticias") and not noticias_ok:   # primeira entrada do noticiário
                b = dict(b, prompt=b["prompt"] + " " + ED["nota_noticias"])
            noticias_ok = True
            usados = escolher(pool, b.get("categorias"), b["n_itens"], vistos)
            if len(usados) < min(3, b["n_itens"]):   # poucas notícias inéditas: completa com as recentes
                extra = escolher(pool, b.get("categorias"), b["n_itens"], {})
                ja = {i["h"] for i in usados}
                usados += [i for i in extra if i["h"] not in ja][:b["n_itens"] - len(usados)]
            for i in usados:
                if i.get("link") and "news.google.com" not in i["link"]:
                    t = texto_materia(i["link"])
                    if len(t) > len(i["resumo"]):
                        i["resumo"] = t
            material = [linha_item(i) for i in usados]
            titulos_bloco1 += [i["titulo"] for i in usados[:3]]
        if len(material) < 2:
            print("  [aviso] material insuficiente; bloco ignorado.")
            continue
        linhas = roteiro(b, material, not abriu, bool(b.get("ultimo")))
        if not linhas:
            print("  [aviso] sem roteiro; bloco ignorado.")
            continue
        pcm = voz_bloco(linhas, b["vozes"])
        if not pcm:
            print("  [aviso] sem áudio; bloco ignorado.")
            continue
        arq = f"{len(blocos) + 1:02d}.mp3"
        para_mp3(pcm, os.path.join(pasta, arq))
        blocos.append(
            {"titulo": b["titulo"], "arquivo": arq, "duracao": round(len(pcm) / TAXA / 2)})
        abriu = True
        roteiros.append(f"## {b['titulo']}\n" + "\n".join(linhas))
        for i in usados:
            vistos[i["h"]] = agora.isoformat()
        if b.get("musica_depois") and not b.get("ultimo"):
            adicionar_musica(estado, pasta, blocos, chamar_noticia=True)

    if not any("arquivo" in x and x.get("tipo") != "musica" for x in blocos):
        shutil.rmtree(pasta, ignore_errors=True)
        sys.exit("Nenhum bloco falado foi gerado.")

    # Programação longa: se faltar duração para a meta da edição (pasta de
    # NotebookLM vazia, episódio curto, bloco que falhou), completa com
    # músicas inteiras antes do encerramento, sem cortar nada já gerado.
    meta = ED.get("meta_minutos")
    tolerancia = ED.get("tolerancia_minutos", 5)
    total = duracao_total(blocos)
    print(f"Duração antes da compensação: {total // 60} min {total % 60} s "
          f"(meta {meta} min ± {tolerancia})")
    tentativas = 0
    while falta_para_meta(duracao_total(blocos), meta, tolerancia) > 0 and tentativas < 40:
        tentativas += 1
        pos = len(blocos) - 1 if blocos and blocos[-1]["titulo"] == "Wrap-up" else None
        if adicionar_musica(estado, pasta, blocos, com_vinheta=False,
                            limite=9999, inserir_antes_de=pos) is None:
            print("  [aviso] sem músicas para compensar a duração.")
            break
    total = duracao_total(blocos)
    if meta and not (meta - tolerancia) * 60 <= total <= (meta + tolerancia) * 60:
        print(f"  [aviso] duração final fora da tolerância: {total // 60} min "
              f"(meta {meta} ± {tolerancia})")

    open(os.path.join(pasta, "roteiro.txt"), "w",
         encoding="utf-8").write("\n\n".join(roteiros))
    man_path = os.path.join(SITE, "programas.json")
    man = json.load(open(man_path)) if os.path.exists(
        man_path) else {"programas": []}
    man["programas"].append({"id": pid, "criado": agora.isoformat(), "edicao": EDICAO, "nome": NOME,
                             "blocos": blocos})
    man["programas"] = man["programas"][-CFG["manter_programas"]:]
    manter = {p["id"] for p in man["programas"]}
    base = os.path.join(SITE, "programas")
    for d in os.listdir(base):
        if d not in manter:
            shutil.rmtree(os.path.join(base, d), ignore_errors=True)
    json.dump(man, open(man_path, "w"), indent=1)
    publicar_estaticos()
    json.dump({"vistos": vistos, "clima_idx": idx_clima % len(cidades), "musicas": estado.get("musicas", []),
               "sacos": estado.get("sacos", {}),
               "vinheta_idx": estado.get("vinheta_idx", 0),
               "vinheta_fim_idx": estado.get("vinheta_fim_idx", 0), "pre": estado.get("pre", {})}, open(ESTADO, "w"))
    enviar_telegram(pid, blocos, pasta)
    total = sum(b["duracao"] for b in blocos)
    print(
        f"Programa {pid}: {len(blocos)} blocos, {total // 60} min {total % 60} s")


if __name__ == "__main__":
    main()

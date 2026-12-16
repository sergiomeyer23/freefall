"""Voz da janela: segurar, falar, soltar.

O som só existe na memória e vai para o Gemini virar texto, e só quando a
configuração tem `"voz": "gemini"`. Sem isso, nada é gravado.
"""

import array
import base64
import io
import json
import re
import shutil
import subprocess
import threading
import urllib.request
import wave

TAXA = 16000
MAXIMO_S = 30
MODELO_GEMINI = "gemini-3.1-flash-lite"
PARAR = {"pare", "para", "parar", "pare tudo", "parar tudo", "cancela", "cancelar", "cancele", "stop"}


class Gravador:
    """Grava o microfone entre `comecar()` e `terminar()`."""

    def __init__(self):
        self._proc = None
        self._leitor = None
        self._som = bytearray()

    @property
    def gravando(self):
        return self._proc is not None

    def comecar(self):
        if self._proc is not None:
            return True
        programa = shutil.which("parecord")
        if programa is None:
            return False
        self._som = som = bytearray()
        self._proc = proc = subprocess.Popen(
            [programa, "--raw", "--format=s16le", f"--rate={TAXA}", "--channels=1", "--latency-msec=30"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def ler():
            while pedaco := proc.stdout.read(3200):
                if len(som) >= TAXA * 2 * MAXIMO_S:
                    proc.terminate()  # microfone nunca fica aberto sem limite
                    break
                som.extend(pedaco)

        self._leitor = threading.Thread(target=ler, daemon=True)
        self._leitor.start()
        return True

    def terminar(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return b""
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
        self._leitor.join(timeout=2)
        som, self._som = bytes(self._som), bytearray()
        return som


def tem_fala(pcm):
    """Falso para toque curto ou silêncio, que o reconhecimento transformaria em palavras inventadas."""
    if len(pcm) < TAXA * 2 * 0.4:
        return False
    amostras = array.array("h", pcm[: len(pcm) // 2 * 2])
    passo = TAXA // 10
    altos = sum(
        1 for i in range(0, len(amostras) - passo + 1, passo)
        if sum(a * a for a in amostras[i:i + passo]) / passo > 300 ** 2)
    return altos >= 2


def limpar(texto):
    """Tira marcas como [BLANK_AUDIO] e (tosse), e espaços sobrando."""
    return " ".join(re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", texto).split()).strip(" \"'")


def e_parar(texto):
    return texto.lower().strip(" .!?,") in PARAR


def _wav(pcm):
    saida = io.BytesIO()
    with wave.open(saida, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TAXA)
        w.writeframes(pcm)
    return saida.getvalue()


def _pedir_json(url, corpo, cabecalhos):
    with urllib.request.urlopen(urllib.request.Request(url, corpo, cabecalhos), timeout=60) as r:
        return json.load(r)


def transcrever(pcm, motor, chave=None):
    """O texto falado. Levanta OSError ou ValueError quando o ouvido não responde."""
    if motor == "gemini" and chave:
        corpo = json.dumps({"contents": [{"parts": [
            {"text": "Transcreva em português do Brasil o que a pessoa diz. Responda só com as palavras ditas."},
            {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(_wav(pcm)).decode()}}]}]}).encode()
        resposta = _pedir_json(
            f"https://generativelanguage.googleapis.com/v1beta/models/{MODELO_GEMINI}:generateContent", corpo,
            {"Content-Type": "application/json", "x-goog-api-key": chave})
        try:
            partes = resposta["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError):
            return ""
        return limpar(" ".join(p.get("text", "") for p in partes))
    raise ValueError("a voz não está configurada")


def escutar_atalho(ao_apertar, ao_soltar):
    """Ctrl+Alt+Espaço em qualquer programa. Falso se o atalho já tiver dono."""
    try:
        from Xlib import XK, X, display

        tela = display.Display()
    except Exception:  # sem python3-xlib ou sem X11: sobra o botão
        return False
    raiz = tela.screen().root
    tecla = tela.keysym_to_keycode(XK.XK_space)
    recusado = []
    # Caps Lock e Num Lock ligados não podem desarmar o atalho.
    for extra in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
        raiz.grab_key(tecla, X.ControlMask | X.Mod1Mask | extra, False, X.GrabModeAsync, X.GrabModeAsync,
                      onerror=lambda *_: recusado.append(True))
    tela.sync()
    if recusado:
        tela.close()
        return False

    def laco():
        apertado = False
        while True:
            e = tela.next_event()
            if e.type == X.KeyPress and e.detail == tecla and not apertado:
                apertado = True
                ao_apertar()
            elif e.type == X.KeyRelease and e.detail == tecla and apertado:
                # A repetição automática finge soltar: confere a tecla de verdade.
                if not tela.query_keymap()[tecla // 8] & (1 << (tecla % 8)):
                    apertado = False
                    ao_soltar()

    threading.Thread(target=laco, daemon=True).start()
    return True

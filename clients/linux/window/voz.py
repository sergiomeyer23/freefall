"""Voz da janela: segurar e falar, ou mãos livres chamando "Computador".

O som só existe na memória e vai para o Gemini virar texto, e só quando a
configuração tem `"voz": "gemini"`. Sem isso, nada é gravado. Em mãos livres
(`"maos_livres": true`) o microfone fica aberto e cada trecho com som vai para
o Gemini; só o que começa com "Computador" vira pedido.
"""

import array
import base64
import contextlib
import io
import json
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.request
import wave
from collections import deque

TAXA = 16000
MAXIMO_S = 30
MODELO_GEMINI = "gemini-3.1-flash-lite"
PARAR = {"pare", "para", "parar", "pare tudo", "parar tudo", "cancela", "cancelar", "cancele", "stop"}
CANCELAR = {"cancela", "cancelar", "cancele", "nao"}
CONFIRMAR = {"confirmar", "confirmo", "confirma", "confirmado"}
BLOCO = TAXA // 10 * 2  # 0,1 s de som
MICROFONE_PAROU = "o microfone parou"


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


def simples(texto):
    """Minúsculas, sem acento nem pontuação nas pontas."""
    sem = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if not unicodedata.combining(c))
    return " ".join(sem.split()).strip(" .!?,;:\"'")


def e_parar(texto):
    return simples(texto) in PARAR


def chamado(texto):
    """O que vem depois de "Computador"; None quando a frase não é para o Freefall."""
    m = re.match(r"\W*(?:(?:ok|ei|oi|o|ô)\W+)?computador\b\W*(.*)", texto, re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else None


def _nivel(bloco):
    amostras = array.array("h", bloco[: len(bloco) // 2 * 2])
    return (sum(a * a for a in amostras) / len(amostras)) ** 0.5 if amostras else 0.0


class Cortador:
    """Separa o som contínuo em falas: começa no som alto e termina em 0,9 s de calma."""

    def __init__(self):
        self.piso = 100.0  # barulho de fundo, ajustado enquanto ninguém fala
        self.antes = deque(maxlen=3)
        self.fala = bytearray()
        self.calmos = 0
        self.inicio = 0.0

    def bloco(self, bloco):
        """A fala completa (bytes) quando ela termina; senão None."""
        nivel = _nivel(bloco)
        alto = nivel > max(350.0, self.piso * 3)
        if not self.fala:
            if not alto:
                self.piso = 0.9 * self.piso + 0.1 * nivel
                self.antes.append(bloco)
                return None
            self.inicio = time.monotonic()
            self.fala += b"".join(self.antes) + bloco
            self.antes.clear()
            self.calmos = 0
            return None
        self.fala += bloco
        self.calmos = 0 if alto else self.calmos + 1
        cheio = len(self.fala) >= TAXA * 2 * MAXIMO_S
        if self.calmos < 9 and not cheio:
            return None
        if cheio:
            self.piso = nivel  # barulho que não acaba: passa a ser o fundo
        pcm = bytes(self.fala)
        self.fala.clear()
        return pcm if tem_fala(pcm) else None


class Ouvinte:
    """Microfone aberto. Para cada fala chama `ao_ouvir(texto, inicio, falha)` em outra linha."""

    def __init__(self, chave, ao_ouvir):
        self._chave = chave
        self._ao_ouvir = ao_ouvir
        self._fila = queue.Queue(maxsize=3)
        self._proc = None

    def comecar(self):
        programa = shutil.which("parecord")
        if programa is None:
            return False
        self._proc = proc = subprocess.Popen(
            [programa, "--raw", "--format=s16le", f"--rate={TAXA}", "--channels=1", "--latency-msec=30"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def ouvir():
            cortador = Cortador()
            while bloco := proc.stdout.read(BLOCO):
                if pcm := cortador.bloco(bloco):
                    with contextlib.suppress(queue.Full):  # atrasado: a fala é descartada
                        self._fila.put_nowait((pcm, cortador.inicio))
            if self._proc is proc:
                self._ao_ouvir("", 0.0, MICROFONE_PAROU)

        def entender():
            while (item := self._fila.get()) is not None and self._proc is proc:
                pcm, inicio = item
                try:
                    texto, falha = transcrever(pcm, "gemini", self._chave), None
                except Exception as e:  # uma resposta estranha não pode deixar o ouvinte surdo
                    texto, falha = "", str(e) or type(e).__name__
                if self._proc is proc and (texto or falha):
                    self._ao_ouvir(texto, inicio, falha)

        threading.Thread(target=ouvir, daemon=True).start()
        threading.Thread(target=entender, daemon=True).start()
        return True

    def parar(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
        # Acorda quem espera. Com a fila cheia ele já vai acordar, e sai.
        with contextlib.suppress(queue.Full):
            self._fila.put_nowait(None)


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

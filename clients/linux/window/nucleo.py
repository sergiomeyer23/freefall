"""Parte sem tela da janela do Freefall: liga o cérebro e o cliente, e traduz o que eles dizem.

A janela nunca captura a tela nem clica: isso é só do `freefall-linux --ipc`.
"""

import json
import os
import secrets
import re
import shlex
import shutil
import socket
import subprocess
import threading
import urllib.request
from collections import deque
from pathlib import Path

AQUI = Path(__file__).resolve().parent
PORTA = int(os.environ.get("FREEFALL_PORTA", "8765"))
PASTA_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "freefall-janela"
PALAVRA = "computador"
ACHAR_NA_TELA = "gemini:gemini-3.5-flash-lite"  # modelo pequeno, só para achar onde clicar
MODELO_PADRAO = "gemini:gemini-3.1-flash-lite"
MODELOS = [MODELO_PADRAO, "ollama:qwen2.5vl:7b", "ollama:qwen2.5vl:3b"]

ERROS = {
    "bad_request": "Não entendi o pedido.",
    "busy": "Já tem um pedido em andamento. Espere terminar ou aperte PARAR.",
    "confirm_expired": "Essa confirmação já tinha fechado. Nada foi feito.",
    "mode": "Não deu para trocar o modo.",
    "brain": "O cérebro está fora do ar.",
    "capture": "Não consegui ver a tela. Parei tudo.",
    "window_silent": "A janela demorou a responder. Parei tudo por segurança.",
    "timeout": "O pedido demorou demais. Parei.",
    "dry_run_only": "Este modelo de teste só funciona em Simulação.",
    "missing_key": "Falta a chave da IA. Abra as Configurações.",
    "voice": "Este cliente não tem suporte a microfone.",
}


def raiz():
    """Pasta com `src/freefall`: instalada ao lado da janela, ou o repositório."""
    if pasta := os.environ.get("FREEFALL_DIR"):
        return Path(pasta)
    for pasta in (AQUI, *AQUI.parents):
        if (pasta / "src" / "freefall").is_dir():
            return pasta
    return AQUI


def achar_cliente():
    if caminho := os.environ.get("FREEFALL_CLIENT"):
        return caminho
    r = raiz()
    for c in (r / "freefall-linux", r / "clients/target/release/freefall-linux", r / "clients/target/debug/freefall-linux"):
        if c.is_file():
            return str(c)
    return shutil.which("freefall-linux") or "freefall-linux"


def achar_python():
    venv = raiz() / ".venv" / "bin" / "python"
    return os.environ.get("FREEFALL_PYTHON") or (str(venv) if venv.is_file() else "python3")


def ler_config():
    try:
        dados = json.loads((PASTA_CONFIG / "config.json").read_text())
    except (OSError, ValueError):
        dados = {}
    return {"modelo": os.environ.get("FREEFALL_MODELO") or dados.get("modelo") or MODELO_PADRAO,
            "maos_livres": bool(dados.get("maos_livres"))}


def registro_de_tempos():
    """Arquivo onde o cérebro e o cliente anotam quanto cada etapa demorou."""
    pasta = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "freefall-janela"
    pasta.mkdir(parents=True, exist_ok=True)
    return str(pasta / "tempos.log")


def salvar_config(dados):
    PASTA_CONFIG.mkdir(parents=True, exist_ok=True)
    (PASTA_CONFIG / "config.json").write_text(json.dumps(dados, indent=1) + "\n")


def _linhas_do_env():
    try:
        return (PASTA_CONFIG / ".env").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []


def ler_chave():
    """A chave do Gemini guardada no .env, ou None."""
    for linha in _linhas_do_env():
        nome, igual, valor = linha.partition("=")
        if igual and nome.strip() == "GEMINI_API_KEY":
            return valor.strip().strip("\"'") or None
    return None


def salvar_chave(chave):
    """Grava no .env (só o dono lê) sem mexer nas outras linhas."""
    linhas = [l for l in _linhas_do_env() if l.partition("=")[0].strip() != "GEMINI_API_KEY"]
    PASTA_CONFIG.mkdir(parents=True, exist_ok=True)
    novo = PASTA_CONFIG / ".env.novo"
    novo.unlink(missing_ok=True)
    with os.fdopen(os.open(novo, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write("\n".join([*linhas, f"GEMINI_API_KEY={chave}"]) + "\n")
    os.replace(novo, PASTA_CONFIG / ".env")


def problema_do_modelo(modelo, tem_chave):
    """O que impede o modelo de funcionar, em português, ou None."""
    fornecedor, _, nome = modelo.partition(":")
    if fornecedor == "gemini" and not tem_chave:
        return "Falta a chave do Gemini. Abra as Configurações e cole a chave."
    if fornecedor == "ollama":
        try:
            with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as r:
                instalados = [m["name"] for m in json.load(r)["models"]]
        except (OSError, ValueError, KeyError):
            return "O Ollama está desligado."
        if nome not in instalados and f"{nome}:latest" not in instalados:
            return f"O modelo {nome} não está instalado no Ollama."
    return None


def texto_do_erro(codigo, mensagem):
    base = ERROS.get(codigo)
    if base is None:
        return f"Erro: {mensagem}"
    # Nestes casos o detalhe (em inglês) ajuda a descobrir a causa.
    if codigo in ("mode", "brain", "capture") and mensagem:
        return f"{base}\nDetalhe: {mensagem}"
    return base


def descrever(linha):
    """Um comando do agente em português; None quando não interessa ao usuário."""
    # O que há no ponto ou no item vem entre parênteses no fim: mostre ao usuário.
    alvo = re.match(r"(.*?\S) \((?!held:)(.*)\)$", linha)
    if alvo and (frase := descrever(alvo[1])):
        avisos = {"unread target": "não consegui ler o que há ali",
                  "the focused element is unknown": "não sei o que está selecionado"}
        return f"{frase} — {avisos[alvo[2]]}" if alvo[2] in avisos else f"{frase} — alvo: {alvo[2]}"
    try:
        partes = shlex.split(linha)
    except ValueError:
        partes = linha.split()
    if not partes:
        return None
    verbo, resto = partes[0].lower(), partes[1:]
    elemento = resto[0] if resto and resto[0].startswith("#") else None
    ponto = f"({resto[0]}, {resto[1]})" if len(resto) >= 2 and not elemento else ""
    onde = f"no item {elemento}" if elemento else f"em {ponto}"
    if verbo in ("say", "note", "task", "inspect", "clear"):
        return None  # "say" chega à parte, como fala
    if verbo == "click":
        botao = " com o botão direito" if "right" in resto else " com o botão do meio" if "middle" in resto else ""
        return f"clicar{botao} {onde}"
    simples = {
        "move": lambda: f"mover o mouse para {ponto}",
        "double": lambda: f"clicar duas vezes {onde}",
        "drag": lambda: f"arrastar de {ponto} para ({resto[2]}, {resto[3]})",
        "scroll": lambda: f"rolar a página {onde}",
        "type": lambda: f"digitar “{resto[-1]}”" + (f" {onde}" if elemento else ""),
        "press": lambda: f"apertar {resto[0]}" if not elemento else f"apertar o item {elemento}",
        "hold": lambda: "segurar " + " ".join(resto),
        "release": lambda: "soltar " + " ".join(resto),
        "wait": lambda: "esperar um pouco",
        "open": lambda: f"abrir {resto[0]}",
        "copy": lambda: "copiar um pedaço da tela",
        "focus": lambda: f"selecionar o item {elemento}",
        "point": lambda: "apontar na tela",
        "done": lambda: "terminar: " + " ".join(resto),
    }
    try:
        return simples[verbo]() if verbo in simples else linha
    except IndexError:
        return linha


def _porta_aberta(porta):
    try:
        socket.create_connection(("127.0.0.1", porta), 0.3).close()
        return True
    except OSError:
        return False


def _ler(fluxo, cauda):
    for linha in fluxo:
        cauda.append(linha.rstrip())


def _encerrar(proc, espera=3.0):
    """Fecha a entrada (os dois processos saem com isso) e insiste se precisar."""
    if proc is None:
        return
    try:
        proc.stdin.close()
    except OSError:
        pass
    for acao in (None, proc.terminate, proc.kill):
        if acao:
            acao()
        try:
            proc.wait(espera)
            return
        except subprocess.TimeoutExpired:
            continue


class Servicos:
    """O cérebro (se ninguém o ligou antes) e um cliente `--ipc`.

    `ao_evento(dict)` e `ao_cair(texto)` são chamados em outra linha de execução.
    """

    def __init__(self, ao_evento, ao_cair, porta=PORTA):
        self.ao_evento = ao_evento
        self.ao_cair = ao_cair
        self.porta = porta
        self.cerebro = None  # só o que nós ligamos
        self.cliente = None
        self._token = None
        self._trava = threading.Lock()
        self._fechado = False
        # Só na memória: nada do que o usuário digita vai para o disco.
        self.cauda_cerebro = deque(maxlen=20)
        self.cauda_cliente = deque(maxlen=20)

    def ligado(self):
        return self.cliente is not None and self.cliente.poll() is None

    def ligar(self, modelo, chave=None, prazo=40.0):
        """Devolve None se ligou, ou o motivo em português."""
        with self._trava:
            if self._fechado:
                return "A janela está fechando."
            if motivo := self._ligar_cerebro(modelo, chave, prazo):
                return motivo
            return self._ligar_cliente()

    def _ligar_cerebro(self, modelo, chave, prazo):
        if self.cerebro is not None and self.cerebro.poll() is None:
            return None
        self.cerebro, self._token = None, None
        if _porta_aberta(self.porta):
            return None  # já tem um rodando: usa, mas sem Ação real
        if motivo := problema_do_modelo(modelo, bool(chave)):
            return motivo
        token = secrets.token_urlsafe(32)
        env = dict(os.environ, FREEFALL_OWNER_TOKEN=token, FREEFALL_EXIT_WITH_APP="1", PYTHONUNBUFFERED="1")
        env["PYTHONPATH"] = str(raiz() / "src")
        # Escuta contínua: só age com o nome, diz "Certo." na hora e anota os tempos.
        env.update(FREEFALL_WAKE_WORD=PALAVRA, FREEFALL_LIVE_ACK="1", FREEFALL_TIMING_LOG=registro_de_tempos())
        if chave:
            env["GEMINI_API_KEY"] = chave
            env["FREEFALL_GROUNDER"] = ACHAR_NA_TELA
            env["FREEFALL_READ_CLICK_TARGETS"] = "1"  # a trava lê o que há no ponto antes de clicar
        PASTA_CONFIG.mkdir(parents=True, exist_ok=True)
        args = [achar_python(), "-P", "-m", "freefall", "serve", "--port", str(self.porta),
                "--provider", modelo, "--decider", "local"]
        try:
            proc = subprocess.Popen(args, env=env, cwd=PASTA_CONFIG, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace")
        except OSError as e:
            return f"Não consegui ligar o cérebro: {e}"
        threading.Thread(target=_ler, args=(proc.stdout, self.cauda_cerebro), daemon=True).start()
        espera = threading.Event()
        for _ in range(int(prazo / 0.2)):
            if proc.poll() is not None or self._fechado:
                break
            if _porta_aberta(self.porta):
                self.cerebro, self._token = proc, token
                return None
            espera.wait(0.2)
        _encerrar(proc)
        ultima = next((l for l in reversed(self.cauda_cerebro) if l.strip()), "sem resposta")
        return f"O cérebro não ligou.\nDetalhe: {ultima[:300]}"

    def _ligar_cliente(self):
        _encerrar(self.cliente)
        env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        env.pop("FREEFALL_OWNER_TOKEN", None)
        env["FREEFALL_TIMING_LOG"] = registro_de_tempos()
        if self._token:
            env["FREEFALL_OWNER_TOKEN"] = self._token
        args = [achar_cliente(), "--ipc", "--brain", f"ws://127.0.0.1:{self.porta}/v1/session"]
        args += shlex.split(os.environ.get("FREEFALL_CLIENT_ARGS", ""))
        try:
            proc = subprocess.Popen(args, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, errors="replace", bufsize=1)
        except OSError as e:
            self.cliente = None
            return f"Não consegui abrir o cliente do Freefall: {e}"
        self.cliente = proc
        threading.Thread(target=_ler, args=(proc.stderr, self.cauda_cliente), daemon=True).start()
        threading.Thread(target=self._eventos, args=(proc,), daemon=True).start()
        return None

    def _eventos(self, proc):
        for linha in proc.stdout:
            try:
                evento = json.loads(linha)
            except ValueError:
                continue
            if proc is self.cliente:
                self.ao_evento(evento)
        proc.wait()
        if proc is self.cliente and not self._fechado:
            ultima = next((l for l in reversed(self.cauda_cliente) if l.strip()), "")
            self.ao_cair(ultima[:300])

    def enviar(self, tipo, **campos):
        if not self.ligado():
            return False
        try:
            self.cliente.stdin.write(json.dumps({"type": tipo, **campos}) + "\n")
            self.cliente.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def desligar(self):
        """Encerra o que nós ligamos, e só isso."""
        cliente, self.cliente = self.cliente, None
        if cliente is not None and cliente.poll() is None:
            try:
                cliente.stdin.write('{"type": "quit"}\n')
                cliente.stdin.flush()
            except (OSError, ValueError):
                pass
        _encerrar(cliente)
        cerebro, self.cerebro, self._token = self.cerebro, None, None
        _encerrar(cerebro)

    def fechar(self):
        self._fechado = True
        with self._trava:
            self.desligar()

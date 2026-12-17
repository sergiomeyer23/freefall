"""As palavras da escuta contínua e o atalho de teclado.

O microfone e o som são do cliente Rust; quem entende a fala é o cérebro, ao
vivo. Aqui só o que a janela precisa para reconhecer "pare", "confirmar" e o
nome "Computador" no texto que ele devolve.
"""

import re
import threading
import unicodedata

PARAR = {"pare", "para", "parar", "pare tudo", "parar tudo", "cancela", "cancelar", "cancele", "stop"}
CANCELAR = {"cancela", "cancelar", "cancele", "nao"}
CONFIRMAR = {"confirmar", "confirmo", "confirma", "confirmado"}


def simples(texto):
    """Minúsculas, sem acento nem pontuação nas pontas."""
    sem = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if not unicodedata.combining(c))
    return " ".join(sem.split()).strip(" .!?,;:\"'")


def chamado(texto):
    """O que vem depois de "Computador"; None quando a frase não é para o Freefall."""
    m = re.match(r"\W*(?:(?:ok|ei|oi)\W+)?computador\b\W*(.*)", texto, re.IGNORECASE | re.DOTALL)
    return m.group(1).strip() if m else None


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

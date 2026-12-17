#!/usr/bin/env python3
"""Janela do Freefall (GTK 3). Só mostra e pede: quem vê a tela e clica é o cliente Rust."""

import os
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Wnck", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Wnck  # noqa: E402

try:  # o ícone ao lado do relógio é do Mint; sem ele a janela funciona igual
    gi.require_version("XApp", "1.0")
    from gi.repository import XApp
except (ImportError, ValueError):
    XApp = None

import nucleo  # noqa: E402
import voz  # noqa: E402

ESTADOS = {"ocioso": "Pronto", "pensando": "Pensando…", "agindo": "Agindo…",
           "pausado": "Pausado, esperando você", "ligando": "Ligando…", "fora": "Desligado"}
CORES = {"ocioso": "#2e9e4f", "pensando": "#d98e04", "agindo": "#1c71d8",
         "pausado": "#d98e04", "ligando": "#888888", "fora": "#c01c28"}
def tela_bloqueada():
    """Falso também quando não há protetor de tela para perguntar."""
    try:
        return Gio.bus_get_sync(Gio.BusType.SESSION).call_sync(
            "org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver", "org.cinnamon.ScreenSaver", "GetActive",
            None, None, Gio.DBusCallFlags.NO_AUTO_START, 500, None).unpack()[0]
    except GLib.Error:
        return False


CSS = b"""
.parar { background: #c01c28; color: white; font-weight: bold; font-size: 120%; text-shadow: none; }
.parar:hover { background: #e01b24; }
.parar label { color: white; }
.aviso { background: #fdf0c4; color: #3d3200; padding: 6px; }
.cartao { border: 2px solid #c01c28; border-radius: 6px; padding: 10px; }
.real { color: #c01c28; font-weight: bold; }
"""


class Janela(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Freefall")
        self.set_icon_name("audio-input-microphone")
        self.set_default_size(520, 640)
        self.config = nucleo.ler_config()
        self.servicos = nucleo.Servicos(
            lambda e: GLib.idle_add(self.ao_evento, e),
            lambda motivo: GLib.idle_add(self.ao_cair, motivo),
        )
        self.modo = "dry-run"  # sempre abre em Simulação
        self.estado = "ligando"
        self.tarefa = False
        self.compacta = False
        self.pendente = None  # pedido esperando o foco voltar ao outro programa
        self.depois_de_ligar = None
        self.ligando = False
        self.confirmacao = None  # (id, hora limite)
        self.ultimo_pedido = ""
        self.ultimo_app = None
        self.antes = None  # tamanho e posição antes de encolher
        self.escuta = False  # escuta contínua pedida
        self.vivo = False  # o cérebro confirmou a sessão de voz
        self.mudo = False
        self.bloqueada = False
        self.pediu_real = False
        self.dormindo = False
        self.chamado_desde = 0.0  # depois de um "Computador" sozinho
        self.chamado_ate = 0.0
        self.cartao_desde = 0.0
        self.fala = ""  # o que foi ouvido na frase atual
        self.fala_inicio = None
        self.falando = False
        self.espera_fala = None
        self.atividade = 0.0
        self.falhas = 0
        self.ultima_falha = 0.0

        self._montar()
        self._seguir_janela_ativa()
        self._bandeja()
        self.tem_atalho = voz.escutar_atalho(lambda: GLib.idle_add(self.alternar_mudo), lambda: None)
        GLib.timeout_add(1000, self._batida)
        self.connect("delete-event", lambda *_: (self.sair(), True)[1])
        self.ligar()
        if self.config["maos_livres"]:
            self.maos.set_active(True)

    # ---------- montagem ----------

    def _montar(self):
        caixa = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=10)
        self.add(caixa)

        topo = Gtk.Box(spacing=8)
        self.rotulo_estado = Gtk.Label(xalign=0)
        topo.pack_start(self.rotulo_estado, True, True, 0)
        self.botao_config = Gtk.Button.new_from_icon_name("preferences-system-symbolic", Gtk.IconSize.BUTTON)
        self.botao_config.set_tooltip_text("Configurações")
        self.botao_config.connect("clicked", lambda *_: self.configurar())
        topo.pack_end(self.botao_config, False, False, 0)
        caixa.pack_start(topo, False, False, 0)

        self.seletor = Gtk.Box(halign=Gtk.Align.CENTER)
        self.seletor.get_style_context().add_class("linked")
        self.simulacao = Gtk.RadioButton.new_with_label(None, "Simulação")
        self.real = Gtk.RadioButton.new_with_label_from_widget(self.simulacao, "Ação real")
        for botao in (self.simulacao, self.real):
            botao.set_mode(False)
            self.seletor.pack_start(botao, False, False, 0)
        self.sinal_modo = self.real.connect("toggled", self.ao_trocar_modo)
        caixa.pack_start(self.seletor, False, False, 0)

        self.maos = Gtk.CheckButton(label="Escuta contínua: diga “Computador, …”", halign=Gtk.Align.CENTER)
        self.maos.connect("toggled", lambda b: self.maos_livres(b.get_active()))
        caixa.pack_start(self.maos, False, False, 0)

        self.nuvem = Gtk.Label(xalign=0, wrap=True, max_width_chars=50)
        self.nuvem.get_style_context().add_class("aviso")
        caixa.pack_start(self.nuvem, False, False, 0)

        self.barra_erro = Gtk.InfoBar(message_type=Gtk.MessageType.ERROR, show_close_button=True)
        self.texto_erro = Gtk.Label(xalign=0, wrap=True, max_width_chars=45, selectable=True)
        self.barra_erro.get_content_area().add(self.texto_erro)
        self.barra_erro.connect("response", lambda b, _r: b.hide())
        caixa.pack_start(self.barra_erro, False, False, 0)

        self.cartao = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.cartao.get_style_context().add_class("cartao")
        titulo = Gtk.Label(xalign=0)
        titulo.set_markup("<b>O Freefall quer fazer isto. Você permite?</b>")
        self.acao = Gtk.Label(xalign=0, wrap=True, max_width_chars=45)
        self.prazo = Gtk.Label(xalign=0)
        botoes = Gtk.Box(spacing=8, homogeneous=True)
        cancelar = Gtk.Button(label="Cancelar")
        permitir = Gtk.Button(label="Permitir")
        cancelar.connect("clicked", lambda *_: self.responder(False))
        permitir.connect("clicked", lambda *_: self.responder(True))
        botoes.pack_start(cancelar, True, True, 0)
        botoes.pack_start(permitir, True, True, 0)
        for w in (titulo, self.acao, self.prazo, botoes):
            self.cartao.pack_start(w, False, False, 0)
        caixa.pack_start(self.cartao, False, False, 0)

        self.historico = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                      left_margin=8, right_margin=8, top_margin=6, bottom_margin=6)
        texto = self.historico.get_buffer()
        texto.create_tag("voce", weight=700, pixels_above_lines=10)
        texto.create_tag("fala", foreground="#1c71d8")
        texto.create_tag("acao", left_margin=24)
        texto.create_tag("erro", foreground="#c01c28")
        self.rolagem = Gtk.ScrolledWindow(vexpand=True, shadow_type=Gtk.ShadowType.IN)
        self.rolagem.add(self.historico)
        caixa.pack_start(self.rolagem, True, True, 0)

        self.linha = Gtk.Box(spacing=6)
        self.entrada = Gtk.Entry(placeholder_text="Escreva o que você quer fazer")
        self.entrada.connect("activate", lambda *_: self.pedir())
        self.enviar = Gtk.Button(label="Enviar")
        self.enviar.connect("clicked", lambda *_: self.pedir())
        self.linha.pack_start(self.entrada, True, True, 0)
        self.linha.pack_start(self.enviar, False, False, 0)
        caixa.pack_start(self.linha, False, False, 0)

        parar = Gtk.Button(label="PARAR")
        parar.get_style_context().add_class("parar")
        parar.set_tooltip_text("Para tudo. Também funciona apertando Esc duas vezes.")
        parar.connect("clicked", lambda *_: self.parar())
        caixa.pack_end(parar, False, False, 0)

        # Fica junto do PARAR: continua à vista quando a janela encolhe.
        self.botao_mudo = Gtk.Button()
        self.botao_mudo.set_tooltip_text("Ctrl+Alt+Espaço em qualquer programa")
        self.botao_mudo.connect("clicked", lambda *_: self.alternar_mudo())
        caixa.pack_end(self.botao_mudo, False, False, 0)
        self.mostrar_mudo()

        estilo = Gtk.CssProvider()
        estilo.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), estilo,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        caixa.show_all()
        self.barra_erro.set_no_show_all(True)
        self.cartao.set_no_show_all(True)
        self.barra_erro.hide()
        self.cartao.hide()
        self.mostrar_estado("ligando")
        self.atualizar_aviso()

    def _bandeja(self):
        self.icone = None
        if XApp is None:
            return
        self.icone = XApp.StatusIcon()
        self.icone.set_name("freefall-janela")
        self.icone.set_icon_name("audio-input-microphone-symbolic")
        self.icone.set_tooltip_text("Freefall")
        menu = Gtk.Menu()
        for nome, acao in (("Mostrar", self.mostrar), ("PARAR", self.parar), ("Sair", self.sair)):
            item = Gtk.MenuItem(label=nome)
            item.connect("activate", lambda _i, a=acao: a())
            menu.append(item)
        menu.show_all()
        self.icone.set_secondary_menu(menu)
        self.icone.connect("activate", lambda *_: self.mostrar())

    def avisar_na_bandeja(self, texto):
        if self.icone:
            self.icone.set_tooltip_text(texto)

    def _seguir_janela_ativa(self):
        tela = Wnck.Screen.get_default()
        if tela is None:
            return
        tela.force_update()
        ignorar = {Wnck.WindowType.DESKTOP, Wnck.WindowType.DOCK}

        def guardar(*_):
            w = tela.get_active_window()
            if w and w.get_pid() != os.getpid() and w.get_window_type() not in ignorar:
                self.ultimo_app = w

        def fechou(_t, w):
            if w == self.ultimo_app:
                self.ultimo_app = None

        tela.connect("active-window-changed", guardar)
        tela.connect("window-closed", fechou)
        # Ao abrir, o programa que estava na frente ainda é o ativo.
        guardar()

    # ---------- aparência ----------

    def mostrar(self):
        self.encolher(False)
        self.present()

    def mostrar_estado(self, estado):
        self.estado = estado
        sim = "simulação" if self.modo == "dry-run" else "AÇÃO REAL"
        nome = ESTADOS[estado]
        if self.escuta:
            if estado == "ocioso":
                nome = "Microfone mudo" if self.mudo else "Ouvindo" if self.vivo else "Ligando a escuta…"
            if self.dormindo and not self.mudo:
                nome += " (dormindo)"
        self.rotulo_estado.set_markup(
            f"<span foreground='{CORES[estado]}' size='large'>●</span> <b>{nome}</b>  ({sim})")
        livre = not self.tarefa and self.pendente is None
        self.seletor.set_sensitive(livre and estado == "ocioso")
        self.botao_config.set_sensitive(livre)
        self.enviar.set_sensitive(livre)

    def atualizar_aviso(self):
        if self.escuta:
            texto = "o som do microfone e imagens da sua tela"
        elif self.config["modelo"].startswith("gemini:"):
            texto = "a imagem da sua tela"
        else:
            texto = ""
        self.nuvem.set_text(f"Atenção: com o Gemini, {texto} vão para o Google." if texto else "")
        self.nuvem.set_visible(bool(texto) and not self.compacta)

    def escrever(self, texto, marca="acao"):
        buffer = self.historico.get_buffer()
        buffer.insert_with_tags_by_name(buffer.get_end_iter(), texto + "\n", marca)
        fim = buffer.create_mark(None, buffer.get_end_iter(), False)
        self.historico.scroll_mark_onscreen(fim)
        buffer.delete_mark(fim)

    def erro(self, texto):
        self.texto_erro.set_text(texto)
        self.texto_erro.show()
        self.barra_erro.show()
        self.escrever(texto, "erro")

    def encolher(self, sim):
        """Durante o pedido: só estado, PARAR e confirmação, num canto e sem pegar o teclado."""
        if sim == self.compacta:
            return
        self.compacta = sim
        for w in (self.rolagem, self.linha, self.seletor, self.maos, self.botao_config):
            w.set_visible(not sim)
        self.atualizar_aviso()
        self.set_accept_focus(not sim)
        self.set_keep_above(sim)
        if sim:
            self.barra_erro.hide()
            if self.get_size()[0] > 320:
                self.antes = (self.get_size(), self.get_position())
        self._acertar_tamanho()

    def _acertar_tamanho(self):
        # O sistema às vezes ignora o primeiro pedido de tamanho, enquanto os
        # itens ainda estão sumindo ou reaparecendo: repete logo depois.
        self._aplicar_tamanho()
        for espera in (150, 500):
            GLib.timeout_add(espera, self._aplicar_tamanho)

    def _aplicar_tamanho(self):
        if not self.compacta:
            if self.antes:
                (largura, altura), (x, y) = self.antes
                self.resize(largura, altura)
                self.move(x, y)
            return False
        largura, altura = 300, 90 if self.confirmacao is None else 300
        tela = self.get_display()
        monitor = tela.get_primary_monitor() or tela.get_monitor(0)
        area = monitor.get_workarea()
        self.resize(largura, altura)
        # A altura real vem do conteúdo; a moldura do sistema ocupa uns 35 px.
        _min, natural = self.get_child().get_preferred_height_for_width(largura)
        altura = max(altura, natural + 20)
        self.move(area.x + area.width - largura - 12, area.y + area.height - altura - 50)
        return False

    # ---------- cérebro e cliente ----------

    def ligar(self, depois=None):
        self.depois_de_ligar = depois
        if self.ligando:
            return
        self.ligando = True
        self.pediu_real = False
        self.vivo = False
        self.mostrar_estado("ligando")
        modelo = self.config["modelo"]
        chave = nucleo.ler_chave()

        def trabalho():
            motivo = self.servicos.ligar(modelo, chave)
            if motivo:
                GLib.idle_add(self.nao_ligou, motivo)

        threading.Thread(target=trabalho, daemon=True).start()

    def nao_ligou(self, motivo):
        self.ligando = False
        self.depois_de_ligar = None
        self.vivo = False
        self.encolher(False)
        self.mostrar_estado("fora")
        self.erro(motivo)

    def ao_cair(self, _ultima_linha_do_log):
        # A causa real, quando há, já chegou como evento "error".
        self.ligando = False
        self.tarefa = False
        self.vivo = False
        self.esquecer_fala()
        self.cancelar_pendente()
        self.fechar_cartao()
        self.encolher(False)
        self.voltar_para_simulacao()
        self.mostrar_estado("fora")
        self.erro("O cliente do Freefall parou. Envie o pedido de novo para religar.")
        if self.escuta and self.contar_falha():
            # Sem isto, quem só usa a voz ficaria sem como religar.
            GLib.timeout_add(5000, lambda: self.escuta and not self.servicos.ligado() and self.ligar() and False)

    def contar_falha(self):
        """Falso depois de três quedas seguidas: aí não insiste."""
        agora = time.monotonic()
        if agora - self.ultima_falha > 60:
            self.falhas = 0
        self.ultima_falha = agora
        self.falhas += 1
        return self.falhas <= 3

    def _batida(self):
        # Sai do laço da própria janela: se ela travar, o cliente para tudo.
        self.servicos.enviar("ping")
        if self.confirmacao:
            resto = max(0, int(self.confirmacao[1] - time.monotonic()))
            self.prazo.set_text(f"Sem resposta em {resto} s = Cancelar")
        self.vigiar_bloqueio()
        parada = (not self.tarefa and self.pendente is None and not self.confirmacao and not self.falando
                  and self.estado == "ocioso" and time.monotonic() - self.atividade > 6)
        if self.compacta and parada:
            self.encolher(False)
        return True

    def vigiar_bloqueio(self):
        """Tela bloqueada: para tudo e desliga o microfone (o agente digitaria no campo da senha)."""
        bloqueada = (self.escuta or self.tarefa or self.bloqueada) and tela_bloqueada()
        if bloqueada and not self.bloqueada:
            self.bloqueada = True
            self.vivo = False
            self.servicos.enviar("live", on=False)
            self.parar()
        elif self.bloqueada and not bloqueada:
            self.bloqueada = False
            self.ouvir()

    def ao_evento(self, e):
        tipo = e.get("type")
        if tipo == "ready":
            self.ligando = False
            self.dormindo = False  # sessão nova no cérebro
            self.modo = e.get("mode", "dry-run")
            self.marcar_modo(self.modo)
            if self.escuta and self.modo == "dry-run" and not self.pediu_real:
                # Mãos livres age de verdade; um pedido à espera sai depois da troca.
                self.pediu_real = True
                self.servicos.enviar("set_mode", mode="drive")
                return False
            if self.depois_de_ligar:
                pedido, self.depois_de_ligar = self.depois_de_ligar, None
                self.mostrar_estado("ocioso")
                self.mandar(pedido)
            elif not self.tarefa and self.pendente is None:
                self.mostrar_estado("ocioso")
            self.ouvir()
        elif tipo == "live":
            self.ao_estado_da_voz(e)
        elif tipo == "transcript":
            self.ao_transcrever(e)
        elif tipo == "activity":
            if e.get("who") == "user":
                self.ao_falar(e.get("active"))
        elif tipo == "state":
            if self.pendente is None:
                self.mostrar_estado(e.get("state", "ocioso"))
            if self.escuta and self.estado in ("pensando", "agindo"):
                self.sair_da_frente()
        elif tipo == "command":
            self.atividade = time.monotonic()
            linha = e.get("line", "")
            # Em Simulação o "done" diz "abri" sem ter aberto nada: não mostra.
            if self.modo == "dry-run" and linha.startswith("done"):
                pass
            elif (desc := nucleo.descrever(linha)) is not None:
                if e.get("ok"):
                    prefixo = "Faria" if e.get("planned") is not None or self.modo == "dry-run" else "Fez"
                    self.escrever(f"{prefixo}: {desc}")
                else:
                    self.escrever(f"Não deu: {desc} ({e.get('error') or 'sem detalhe'})", "erro")
        elif tipo == "say":
            self.escrever(f"Freefall: {e.get('text', '')}", "fala")
        elif tipo == "confirm_request":
            self.abrir_cartao(e)
        elif tipo == "confirm_closed":
            self.fechar_cartao()
            self.escrever("Você permitiu." if e.get("approved") else "Cancelado: nada foi feito.")
        elif tipo == "done":
            self.tarefa = False
            self.fechar_cartao()
            self.encolher(False)
            if e.get("status") != "done":
                self.escrever("Parado.")
            elif self.modo == "dry-run":
                self.escrever("Fim da simulação: nada foi feito de verdade. "
                              "Passos repetidos são normais aqui, porque a tela não muda.")
            else:
                self.escrever("Pronto.")
            self.mostrar_estado("ocioso")
        elif tipo == "error":
            codigo = e.get("code", "")
            if codigo == "mode":
                self.marcar_modo(self.modo)
                if self.depois_de_ligar:
                    self.depois_de_ligar = None
                    self.escrever("Não fiz o pedido: a Ação real não ligou.", "erro")
                self.ouvir()  # escuta assim mesmo, em Simulação
            self.erro(nucleo.texto_do_erro(codigo, e.get("message", "")))
            if codigo == "capture" and self.tarefa and self.estado == "ocioso":
                self.tarefa = False  # o pedido nem chegou a começar
                self.encolher(False)
                self.mostrar_estado("ocioso")
        return False

    # ---------- ações do usuário ----------

    def pedir(self):
        texto = self.entrada.get_text().strip()
        if not texto or self.tarefa or self.pendente is not None:
            return
        self.entrada.set_text("")
        self.pedir_texto(texto)

    def pedir_texto(self, texto):
        self.barra_erro.hide()
        self.ultimo_pedido = texto
        self.escrever(f"Você: {texto}", "voce")
        if not self.servicos.ligado():
            self.ligar(depois=texto)
        elif self.ligando:
            self.depois_de_ligar = texto
        else:
            self.mandar(texto)

    # ---------- escuta contínua ----------
    # Quem age é o cérebro, ao vivo. A janela só mostra o que ouviu e trata o
    # que é dela: parar, dormir e a resposta a uma confirmação.

    def maos_livres(self, ligar):
        if ligar == self.escuta:
            return
        if ligar and not nucleo.ler_chave():
            self.erro("Falta a chave do Gemini. Abra as Configurações e cole a chave.")
            self.maos.set_active(False)
            return
        self.escuta, self.dormindo, self.falhas = ligar, False, 0
        if not ligar:
            self.vivo = self.mudo = False
            self.esquecer_fala()
            self.servicos.enviar("live", on=False)
            self.servicos.enviar("mute", on=False)
        self.config["maos_livres"] = ligar
        nucleo.salvar_config(self.config)
        self.mostrar_mudo()
        self.atualizar_aviso()
        self.mostrar_estado(self.estado)
        if not ligar:
            return
        if self.modo == "dry-run" and not self.ligando and not self.tarefa and self.servicos.ligado():
            self.pediu_real = True
            self.servicos.enviar("set_mode", mode="drive")  # o "ready" liga a escuta
        else:
            self.ouvir()

    def ouvir(self):
        if self.escuta and not self.bloqueada and not self.ligando and self.servicos.ligado():
            if self.mudo:
                self.servicos.enviar("mute", on=True)
            self.servicos.enviar("live", on=True)

    def alternar_mudo(self):
        if not self.escuta:
            self.maos.set_active(True)
            return False
        self.mudo = not self.mudo
        if self.mudo:
            self.esquecer_fala()
        self.servicos.enviar("mute", on=self.mudo)
        self.mostrar_mudo()
        self.mostrar_estado(self.estado)
        return False

    def mostrar_mudo(self):
        if not self.escuta:
            self.botao_mudo.set_label("Ligar o microfone")
        elif self.mudo:
            self.botao_mudo.set_label("Microfone mudo: voltar a ouvir")
        else:
            self.botao_mudo.set_label("Silenciar o microfone")

    def ao_estado_da_voz(self, e):
        estava, self.vivo = self.vivo, bool(e.get("on")) and self.escuta
        falha = e.get("error")
        if self.vivo and not estava and not self.mudo:
            self.avisar_na_bandeja("Freefall: ouvindo")
        if falha and self.escuta:
            self.dormindo = False
            self.esquecer_fala()
            self.erro(f"A escuta parou.\nDetalhe: {falha[:200]}")
            if self.contar_falha():
                GLib.timeout_add(5000, lambda: self.ouvir() and False)
            else:
                self.erro("Desisti de religar a escuta. Marque “Escuta contínua” de novo para tentar.")
                self.escuta = self.mudo = False
                self.maos.set_active(False)  # sem salvar: na próxima vez ela volta sozinha
                self.mostrar_mudo()
                self.atualizar_aviso()
        self.mostrar_estado(self.estado)

    def ao_falar(self, comecou):
        self.atividade = time.monotonic()
        self.falando = bool(comecou)
        if comecou:
            self.fechar_fala()  # a frase anterior não se mistura com esta
            self.fala_inicio = time.monotonic()
        elif self.fala:
            self.esperar_fala(700)

    def ao_transcrever(self, e):
        texto = e.get("text", "").strip()
        if not texto:
            return
        if e.get("role") != "user":
            if e.get("final"):
                self.escrever(f"Freefall: {texto}", "fala")
            return
        self.atividade = time.monotonic()
        if self.fala_inicio is None:
            self.fala_inicio = time.monotonic()
        self.fala = texto
        ordem = voz.chamado(texto)
        if ordem and not self.dormindo and not self.confirmacao and not self.mudo:
            dito = voz.simples(ordem)
            if dito not in voz.PARAR | voz.CONFIRMAR | {"dormir", "acordar"}:
                self.ultimo_pedido = ordem
                self.sair_da_frente()  # o cérebro pode agir antes de a frase fechar aqui
        if e.get("final"):
            self.fechar_fala()
        else:
            self.esperar_fala(1500 if self.falando else 700)

    def esperar_fala(self, ms):
        if self.espera_fala is not None:
            GLib.source_remove(self.espera_fala)

        def venceu():
            self.espera_fala = None
            self.fechar_fala()
            return False

        self.espera_fala = GLib.timeout_add(ms, venceu)

    def esquecer_fala(self):
        if self.espera_fala is not None:
            GLib.source_remove(self.espera_fala)
        self.espera_fala, self.fala, self.fala_inicio, self.falando = None, "", None, False

    def fechar_fala(self):
        texto, inicio = self.fala, self.fala_inicio
        falando = self.falando
        self.esquecer_fala()
        self.falando = falando
        if texto:
            self.ouvi_livre(texto, inicio)

    def ouvi_livre(self, texto, inicio):
        ordem = voz.chamado(texto)
        dito = voz.simples(texto if ordem is None else ordem)
        # Com a tela bloqueada só "pare" vale.
        if dito not in voz.PARAR and tela_bloqueada():
            return
        ocupado = self.tarefa or self.pendente is not None or self.estado in ("pensando", "agindo", "pausado")
        if ordem is None and inicio <= self.chamado_ate:
            ordem, desde = texto, self.chamado_desde  # "Computador" ... pausa ... o pedido
        else:
            desde = inicio
        if self.confirmacao:
            if dito in voz.CANCELAR:
                self.responder(False)
            elif dito in voz.PARAR:
                self.parar()
            elif ordem == "":
                self.chamado_desde, self.chamado_ate = inicio, time.monotonic() + 8
            # Permitir exige o nome, e uma fala que começou com o cartão já na tela
            # (a folga cobre o atraso até o aviso de fala chegar).
            elif ordem is not None and dito in voz.CONFIRMAR and min(inicio, desde) > self.cartao_desde + 0.6:
                self.chamado_ate = 0.0
                self.responder(True)
            return
        if ocupado and dito in voz.PARAR:  # parar não precisa do nome
            self.escrever(f"Você falou: {texto}", "voce")
            self.parar()
            return
        if ordem is None:
            return  # não é comigo: a frase é descartada
        self.chamado_ate = 0.0
        if self.dormindo:
            if dito == "acordar":
                self.dormindo = False
                self.mostrar_estado(self.estado)
        elif not ordem:
            self.chamado_desde, self.chamado_ate = inicio, time.monotonic() + 8
        elif dito == "dormir":
            self.dormindo = True
            self.escrever("Dormindo. Diga “Computador, acordar”.", "fala")
            self.mostrar_estado(self.estado)
        elif dito in voz.PARAR:
            self.parar()
        elif dito not in voz.CONFIRMAR:
            self.barra_erro.hide()
            self.ultimo_pedido = ordem
            self.escrever(f"Você: {ordem}", "voce")

    def sair_da_frente(self):
        """Antes de o agente agir: encolhe e devolve o teclado ao outro programa."""
        self.atividade = time.monotonic()
        tinha_foco = self.is_active()
        self.encolher(True)
        if tinha_foco:
            self.focar_outro()

    def focar_outro(self):
        if self.ultimo_app is not None:
            self.ultimo_app.activate(Gtk.get_current_event_time() or int(GLib.get_monotonic_time() / 1000) & 0xFFFFFFFF)

    def mandar(self, texto):
        """Devolve o foco ao outro programa, encolhe e só então envia."""
        self.encolher(True)
        self.focar_outro()

        def agora():
            self.pendente = None
            if self.servicos.enviar("task", text=texto):
                self.tarefa = True
                self.mostrar_estado("pensando")
            else:
                self.encolher(False)
                self.mostrar_estado("fora")
                self.erro("Não consegui enviar: o cliente está desligado.")
            return False

        self.pendente = GLib.timeout_add(500, agora)
        self.mostrar_estado("pensando")

    def cancelar_pendente(self):
        if self.pendente is not None:
            GLib.source_remove(self.pendente)
            self.pendente = None
            return True
        return False

    def parar(self):
        self.depois_de_ligar = None
        self.dormindo = False  # a escuta recomeça numa sessão nova
        antes_de_enviar = self.cancelar_pendente()
        self.servicos.enviar("stop")
        if antes_de_enviar or not self.tarefa:
            self.encolher(False)
            if antes_de_enviar:
                self.escrever("Parado antes de começar.")
                self.mostrar_estado("ocioso")

    def abrir_cartao(self, e):
        self.confirmacao = (e.get("id"), time.monotonic() + float(e.get("deadline_s", 0)))
        self.cartao_desde = time.monotonic()
        self.chamado_ate = 0.0  # um "Computador" dito antes não vale para o cartão
        acao = e.get("action", "")
        desc = nucleo.descrever(acao) or acao
        self.acao.set_markup(
            f"<b>{GLib.markup_escape_text(desc[:1].upper() + desc[1:])}</b>\n"
            f"Seu pedido: “{GLib.markup_escape_text(self.ultimo_pedido)}”\n"
            f"<small>Comando exato: {GLib.markup_escape_text(acao)}</small>"
            + ("\n\nDiga <b>“Computador, confirmar”</b> ou <b>“cancelar”</b>." if self.escuta and not self.mudo else ""))
        self.prazo.set_text(f"Sem resposta em {int(e.get('deadline_s', 0))} s = Cancelar")
        self.cartao.set_no_show_all(False)
        self.cartao.show_all()
        if self.compacta:
            self._acertar_tamanho()
        self.avisar_na_bandeja("Freefall: esperando sua confirmação")

    def fechar_cartao(self):
        if self.confirmacao is None:
            return
        self.confirmacao = None
        self.cartao.hide()
        self.avisar_na_bandeja("Freefall")
        if self.compacta:
            self._acertar_tamanho()

    def responder(self, permitir):
        if not self.confirmacao:
            return
        pedido = self.confirmacao[0]

        def enviar():
            self.servicos.enviar("confirm", id=pedido, approved=permitir)
            return False

        # O clique em Permitir trouxe o foco para cá. A tecla aprovada tem que
        # cair no programa onde o agente estava, não nesta janela.
        if permitir and self.ultimo_app is not None:
            self.focar_outro()
            GLib.timeout_add(300, enviar)
        else:
            enviar()

    def marcar_modo(self, modo):
        with self.real.handler_block(self.sinal_modo):
            (self.real if modo == "drive" else self.simulacao).set_active(True)

    def voltar_para_simulacao(self):
        self.modo = "dry-run"
        self.marcar_modo("dry-run")

    def ao_trocar_modo(self, botao):
        modo = "drive" if botao.get_active() else "dry-run"
        if modo == self.modo:
            return
        self.pediu_real = True  # escolha feita à mão: as mãos livres não passam por cima
        if modo == "drive" and not self.escuta:
            dialogo = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                        buttons=Gtk.ButtonsType.NONE, text="Ligar a Ação real?")
            dialogo.format_secondary_text(
                "O Freefall vai mover o mouse e digitar de verdade no seu computador.\n"
                "Para parar: botão PARAR ou Esc duas vezes.\n"
                "Antes de enviar, apagar, comprar, pagar ou digitar senha, ele deve pedir permissão.")
            dialogo.add_buttons("Continuar em Simulação", Gtk.ResponseType.CANCEL, "Ligar Ação real", Gtk.ResponseType.OK)
            dialogo.set_default_response(Gtk.ResponseType.CANCEL)
            resposta = dialogo.run()
            dialogo.destroy()
            if resposta != Gtk.ResponseType.OK:
                self.marcar_modo("dry-run")
                return
        if not self.servicos.enviar("set_mode", mode=modo):
            self.marcar_modo(self.modo)

    def configurar(self):
        dialogo = Gtk.Dialog(title="Configurações", transient_for=self, modal=True)
        dialogo.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Salvar", Gtk.ResponseType.OK)
        grade = Gtk.Grid(column_spacing=8, row_spacing=8, margin=12)
        dialogo.get_content_area().add(grade)

        modelos = Gtk.ComboBoxText.new_with_entry()
        for m in nucleo.MODELOS:
            modelos.append_text(m)
        modelos.get_child().set_text(self.config["modelo"])
        modelos.set_hexpand(True)
        chave = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD,
                          placeholder_text="já salva" if nucleo.ler_chave() else "cole a chave aqui")
        ajuda = Gtk.Label(xalign=0, use_markup=True,
                          label="<a href='https://aistudio.google.com/apikey'>Criar uma chave grátis</a>")
        nota = Gtk.Label(xalign=0, wrap=True, max_width_chars=40,
                         label="gemini: roda na nuvem do Google. ollama: roda só no seu computador (lento nesta máquina).")
        for linha, (nome, widget) in enumerate((("Modelo de IA", modelos), ("Chave do Gemini", chave))):
            grade.attach(Gtk.Label(label=nome, xalign=0), 0, linha, 1, 1)
            grade.attach(widget, 1, linha, 1, 1)
        grade.attach(ajuda, 1, 2, 1, 1)
        grade.attach(nota, 0, 3, 2, 1)
        dialogo.show_all()
        salvar = dialogo.run() == Gtk.ResponseType.OK
        modelo = modelos.get_child().get_text().strip()
        nova = chave.get_text().strip()
        dialogo.destroy()
        if not salvar:
            return
        if nova:
            try:
                nucleo.salvar_chave(nova)
            except OSError as e:
                self.erro(f"Não consegui guardar a chave: {e.strerror}")
        mudou = bool(modelo) and modelo != self.config["modelo"]
        if mudou:
            self.config["modelo"] = modelo
            nucleo.salvar_config(self.config)
            self.atualizar_aviso()
        if mudou or nova or not self.servicos.ligado():
            if self.servicos.cerebro is None and self.servicos.ligado() and (mudou or nova):
                self.erro("O cérebro em uso não foi ligado por esta janela. A mudança vale quando ele for reiniciado.")
                return
            self.voltar_para_simulacao()
            self.mostrar_estado("ligando")
            threading.Thread(target=lambda: (self.servicos.desligar(), GLib.idle_add(self.ligar)), daemon=True).start()

    def sair(self):
        self.cancelar_pendente()
        self.esquecer_fala()
        self.hide()
        self.servicos.fechar()
        self.get_application().quit()


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=os.environ.get("FREEFALL_APP_ID", "org.freefall.Janela"),
                         flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.janela = None

    def do_activate(self):
        if self.janela is None:
            self.janela = Janela(self)
            self.janela.present()
        else:
            self.janela.mostrar()


def main():
    if os.geteuid() == 0:
        print("Não rode a janela como root.", file=sys.stderr)
        return 1
    GLib.set_prgname("freefall-janela")
    app = App()
    for sinal in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sinal, lambda: (app.janela and app.janela.sair(), False)[1])
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())

"""A janela na escuta contínua: quem pode aprovar, e que ouvir não vira um segundo pedido."""

import time
import unittest
from unittest import mock

try:
    import janela
except (ImportError, ValueError):  # sem GTK/Wnck não há janela para testar
    janela = None


@unittest.skipIf(janela is None, "sem GTK")
class Escuta(unittest.TestCase):
    def setUp(self):
        self.j = mock.Mock(tarefa=False, pendente=None, estado="ocioso", dormindo=False,
                           confirmacao=None, chamado_ate=0.0, chamado_desde=0.0, cartao_desde=0.0)
        trava = mock.patch.object(janela, "tela_bloqueada", return_value=False)
        self.bloqueada = trava.start()
        self.addCleanup(trava.stop)

    def ouvir(self, texto, inicio=None):
        janela.Janela.ouvi_livre(self.j, texto, time.monotonic() if inicio is None else inicio)

    def test_ouvir_nao_manda_um_segundo_pedido(self):
        self.ouvir("Computador, abra o YouTube.")
        self.assertEqual(self.j.ultimo_pedido, "abra o YouTube.")
        self.j.pedir_texto.assert_not_called()
        self.j.mandar.assert_not_called()

    def test_conversa_sem_o_nome_nao_aparece_nem_para_nada(self):
        self.ouvir("apague tudo")
        self.ouvir("pare")  # ocioso: não há o que parar
        self.j.escrever.assert_not_called()
        self.j.parar.assert_not_called()

    def test_pare_sem_o_nome_quando_o_agente_age_ao_vivo(self):
        self.j.estado = "agindo"
        self.ouvir("Pare!")
        self.j.parar.assert_called_once()

    def cartao(self):
        self.j.confirmacao = ("c1", time.monotonic() + 60)
        self.j.cartao_desde = time.monotonic() - 5

    def test_permitir_exige_o_nome_e_fala_nova(self):
        self.cartao()
        self.ouvir("confirmar")
        self.ouvir("Computador, confirmar", inicio=self.j.cartao_desde - 1)  # começou antes do cartão
        self.ouvir("Computador, confirmar", inicio=self.j.cartao_desde + 0.1)  # folga do atraso
        self.j.responder.assert_not_called()
        self.ouvir("Computador, confirmar.")
        self.j.responder.assert_called_once_with(True)

    def test_nome_e_confirmar_em_duas_frases(self):
        self.cartao()
        self.ouvir("Computador.")
        self.ouvir("Confirmar.")
        self.j.responder.assert_called_once_with(True)

    def test_nome_dito_antes_do_cartao_nao_aprova(self):
        self.cartao()
        self.j.chamado_desde, self.j.chamado_ate = self.j.cartao_desde - 1, time.monotonic() + 8
        self.ouvir("confirmar")
        self.j.responder.assert_not_called()

    def test_cancelar_nao_precisa_do_nome(self):
        self.cartao()
        self.ouvir("não")
        self.j.responder.assert_called_once_with(False)

    def test_tela_bloqueada_so_aceita_parar(self):
        self.bloqueada.return_value = True
        self.cartao()
        self.ouvir("Computador, confirmar")
        self.j.responder.assert_not_called()


if __name__ == "__main__":
    unittest.main()

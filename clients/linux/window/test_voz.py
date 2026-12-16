import array
import unittest

import voz


class Voz(unittest.TestCase):
    def test_silencio_e_toque_curto_nao_viram_pedido(self):
        self.assertFalse(voz.tem_fala(b""))
        self.assertFalse(voz.tem_fala(bytes(voz.TAXA * 2)))
        fala = array.array("h", [3000, -3000] * (voz.TAXA // 2)).tobytes()
        self.assertTrue(voz.tem_fala(fala))
        self.assertFalse(voz.tem_fala(fala[: voz.TAXA // 2]))

    def test_texto(self):
        self.assertEqual(voz.limpar(" [BLANK_AUDIO] abra o  YouTube (tosse)"), "abra o YouTube")
        self.assertTrue(voz.e_parar("Pare!"))
        self.assertFalse(voz.e_parar("para o YouTube"))

    def test_so_o_que_chama_computador_vira_pedido(self):
        self.assertEqual(voz.chamado("Computador, abra o YouTube."), "abra o YouTube.")
        self.assertEqual(voz.chamado("Ok computador"), "")
        self.assertIsNone(voz.chamado("abra o YouTube"))
        self.assertIsNone(voz.chamado("meu computador está lento"))
        self.assertIsNone(voz.chamado("computadores são caros"))
        self.assertEqual(voz.simples("Não!"), "nao")

    def test_cortador_separa_uma_fala(self):
        alto = array.array("h", [3000, -3000] * (voz.BLOCO // 4)).tobytes()
        calmo = bytes(voz.BLOCO)
        cortador = voz.Cortador()
        saidas = [cortador.bloco(b) for b in [calmo] * 5 + [alto] * 5 + [calmo] * 12]
        falas = [f for f in saidas if f]
        self.assertEqual(len(falas), 1)
        self.assertEqual(len(falas[0]), (3 + 5 + 9) * voz.BLOCO)
        self.assertEqual([f for f in (voz.Cortador().bloco(calmo) for _ in range(50)) if f], [])

    def test_sem_configuracao_nao_envia(self):
        with self.assertRaises(ValueError):
            voz.transcrever(b"", None)


if __name__ == "__main__":
    unittest.main()

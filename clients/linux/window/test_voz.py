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

    def test_sem_configuracao_nao_envia(self):
        with self.assertRaises(ValueError):
            voz.transcrever(b"", None)


if __name__ == "__main__":
    unittest.main()

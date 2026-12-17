import unittest

import voz


class Voz(unittest.TestCase):
    def test_so_o_que_chama_computador(self):
        self.assertEqual(voz.chamado("Computador, abra o YouTube."), "abra o YouTube.")
        self.assertEqual(voz.chamado("Ok computador"), "")
        self.assertIsNone(voz.chamado("abra o YouTube"))
        self.assertIsNone(voz.chamado("meu computador está lento"))
        self.assertIsNone(voz.chamado("o computador está lento"))
        self.assertIsNone(voz.chamado("computadores são caros"))
        self.assertEqual(voz.simples("Não!"), "nao")


if __name__ == "__main__":
    unittest.main()

"""Testes da parte sem tela. Rodar: python3 -m unittest discover -s clients/linux/window

O teste de ponta a ponta usa o cérebro de mentira (fake:demo) e o cliente com
`--fake`: nada é capturado, clicado ou enviado para fora. Ele é pulado se o
cliente não estiver compilado.
"""

import os
import queue
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nucleo


class Traducao(unittest.TestCase):
    def test_comandos(self):
        casos = {
            "move 640 360": "mover o mouse para (640, 360)",
            "click 10 20 right": "clicar com o botão direito em (10, 20)",
            "click #4": "clicar no item #4",
            'type "olá mundo"': "digitar “olá mundo”",
            "press ctrl+c": "apertar ctrl+c",
            'open "Calculadora"': "abrir Calculadora",
            'say "oi"': None,
            "drag 1 2": "drag 1 2",  # incompleto: mostra como veio, sem quebrar
        }
        for linha, esperado in casos.items():
            self.assertEqual(nucleo.descrever(linha), esperado, linha)

    def test_erros(self):
        self.assertIn("PARAR", nucleo.texto_do_erro("busy", "a task is already running"))
        self.assertIn("boom", nucleo.texto_do_erro("capture", "boom"))
        self.assertIn("xyz", nucleo.texto_do_erro("novo_codigo", "xyz"))

    def test_chave_no_env(self):
        with tempfile.TemporaryDirectory() as pasta, mock.patch.object(nucleo, "PASTA_CONFIG", Path(pasta)):
            self.assertIsNone(nucleo.ler_chave())
            (Path(pasta) / ".env").write_text("OUTRA=1\nGEMINI_API_KEY=velha\n")
            nucleo.salvar_chave("nova=com-igual")
            self.assertEqual(nucleo.ler_chave(), "nova=com-igual")
            self.assertEqual((Path(pasta) / ".env").read_text(), "OUTRA=1\nGEMINI_API_KEY=nova=com-igual\n")
            self.assertEqual((Path(pasta) / ".env").stat().st_mode & 0o777, 0o600)

    def test_modelo(self):
        self.assertIn("chave", nucleo.problema_do_modelo("gemini:x", False))
        self.assertIsNone(nucleo.problema_do_modelo("gemini:x", True))
        with mock.patch("urllib.request.urlopen", side_effect=OSError):
            self.assertIn("desligado", nucleo.problema_do_modelo("ollama:x:1b", False))


def porta_livre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(Path(nucleo.achar_cliente()).is_file(), "cliente não compilado")
class PontaAPonta(unittest.TestCase):
    def esperar(self, tipo):
        vistos = []
        for _ in range(200):
            e = self.eventos.get(timeout=20)
            vistos.append(e)
            if e["type"] == tipo:
                return vistos
        self.fail(f"sem {tipo}")

    def test_tres_pedidos_e_nada_sobra(self):
        self.eventos = queue.Queue()
        porta = porta_livre()
        with mock.patch.dict(os.environ, {"FREEFALL_CLIENT_ARGS": "--fake"}):
            s = nucleo.Servicos(self.eventos.put, lambda m: self.eventos.put({"type": "caiu", "m": m}), porta)
            self.addCleanup(s.fechar)
            self.assertIsNone(s.ligar("fake:demo"))
            self.assertEqual(self.esperar("ready")[-1]["mode"], "dry-run")
            for n in range(3):
                self.assertTrue(s.enviar("task", text=f"pedido {n}"))
                vistos = self.esperar("done")
                self.assertEqual(vistos[-1]["status"], "done")
                self.assertTrue(any(e["type"] == "command" for e in vistos))
            cerebro, cliente = s.cerebro, s.cliente
            s.fechar()
        self.assertIsNotNone(cerebro.poll())
        self.assertIsNotNone(cliente.poll())
        self.assertFalse(nucleo._porta_aberta(porta))


if __name__ == "__main__":
    unittest.main()

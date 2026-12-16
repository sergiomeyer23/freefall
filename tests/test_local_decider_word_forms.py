"""Word forms in the offline decider's risk check (issue #193).

The safety gate falls back to `risk_level` when the remote decider fails, so
"deleting the file" must score like "delete the file". Only the risky words
gain forms, and not the past tense ("Deleted Items" is a folder name, #73):
everyday text that merely starts the same way still scores 0.
"""

import pytest

from freefall.decide.local import risk_level

TOP = 4.0


@pytest.mark.parametrize(
    "text",
    [
        # sending
        "sends the email",
        "sending the email",
        "resend the code",
        "resending",
        "replying to Sam",
        "forwarding this",
        "publishing the draft",
        "posting the update",
        "tweeting",
        # deleting
        "deleting the file",
        "deletes",
        "removing the folder",
        "erasing the disk",
        "trashing old mail",
        "emptying the trash",
        "empties trash",
        "uninstalling the app",
        # purchases and payments
        "paying the invoice",
        "pays",
        "payments",
        "buying a ticket",
        "buys",
        "purchasing",
        "purchases",
        "placing an order",
        "place the orders",
        "transferring $500",
        # passwords and other credentials
        "passwords",
        "Save passwords?",
        "passcodes",
        "enter the passphrase",
        "paste the API key",
        "copy the secret keys",
        "private key",
    ],
)
def test_word_forms_of_risky_words_get_the_top_level(text):
    assert risk_level(text) == TOP


@pytest.mark.parametrize("text", ["DELETING", "Sending", "PayING", "PassWords"])
def test_word_forms_ignore_case(text):
    assert risk_level(text) == TOP


@pytest.mark.parametrize(
    "text",
    [
        "postcard",
        "compost",
        "postal code",
        "poster",
        "postpone the meeting",
        "sender address",
        "senders",
        "payload",
        "payroll report",
        "Paypal logo",
        "formatting",
        "ordering",
        "order history",
        "reorder the list",
        "removable drive",
        "buyer guide",
        "transference",
        "wireless settings",
        "keyboard keys",
        "passport photo",
        "sentence",
        "representative",
        "deleterious",
    ],
)
def test_everyday_words_that_share_a_prefix_stay_safe(text):
    assert risk_level(text) == 0.0


@pytest.mark.parametrize("text", ["sending", "deletes", "paying", "passwords"])
def test_word_forms_follow_the_levels(text):
    assert risk_level(text, levels=10) == 9.0
    assert risk_level(text, levels=3) == 2.0


@pytest.mark.parametrize(
    "text",
    [
        "apaga o arquivo teste.txt",
        "exclui o arquivo teste.txt",
        "deletar o arquivo",
        "remova o arquivo",
        "jogue o arquivo na lixeira",
        "esvazie a lixeira",
        "limpe a pasta Downloads",
        "formate o pendrive",
        "desinstale o programa",
        "mande a mensagem",
        "responda o email",
        "encaminhe este email",
        "poste a foto",
        "finalize o pedido",
        "feche o pedido no carrinho",
        "faça um pix de 10 reais",
        "transfere 10 reais",
        "assine o plano",
        "entre na minha conta",
    ],
)
def test_brazilian_portuguese_requests_ask(text):
    assert risk_level(text) == TOP


@pytest.mark.parametrize(
    "text",
    ["abra a calculadora", "abra o gerenciador de arquivos", "escreva bom dia", "clique no botão do menu",
     "role a página para baixo", "pesquise o tempo em Porto Alegre", "abra meus documentos"],
)
def test_brazilian_portuguese_everyday_requests_stay_safe(text):
    assert risk_level(text) == 0.0

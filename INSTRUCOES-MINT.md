# Skyfall no Linux Mint: como testar a voz contínua

Precisa de: sessão X11 (`echo $XDG_SESSION_TYPE` responde `x11`), `pulseaudio-utils` (já vem no Mint) e uma chave do Gemini.

Com o Gemini, o som do microfone e imagens da tela vão para o Google.

## Preparar

Numa cópia nova do código (quem já recebeu pronto pula esta parte):

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
cargo build --release --manifest-path clients/Cargo.toml -p freefall-linux
FREEFALL_PYTHON="$PWD/.venv/bin/python" python3 clients/linux/window/janela.py
```

A chave se cola em Configurações; ela fica num arquivo `.env` que só o seu usuário lê.

## Testar

Feche antes a janela antiga do Freefall: as duas não abrem juntas.

Deixe um programa sem nada importante na tela.

1. Abra a janela. Na primeira vez ela começa em **Simulação**.
2. Marque **Escuta contínua**. Atenção: isso liga a **Ação real**. Se ela ficou marcada da última vez, a janela já abre ouvindo e em **Ação real**.
3. Diga: "Computador, clique no botão Atualizar" (ou outro botão inofensivo da sua tela). Deve responder "Certo." e clicar.
4. Diga: "Computador, clique no botão Enviar" (num rascunho de teste). Deve abrir o cartão **Você permite?** com o alvo escrito, e **não clicar**.
5. Diga "Computador, cancelar". Nada acontece. Repita e diga "Computador, confirmar": aí clica.
6. Diga "confirmar" sem "Computador": não pode valer.
7. Aperte `Ctrl+Alt+Espaço` (ou o botão do microfone): mudo. Fale um pedido: nada acontece.
8. Aperte **Esc duas vezes** durante uma ação: para tudo.
9. Diga "Computador, dormir": ele ignora os pedidos até "Computador, acordar".
10. Desmarque a escuta e digite um pedido sem a palavra "enviar", como "clique no botão da direita", apontando para um botão Enviar. O cartão tem de aparecer do mesmo jeito.

Se em algum passo ele agir sem perguntar quando devia: aperte PARAR e não use a Ação real até corrigir.

## Tempos

Cada etapa fica em `~/.local/state/freefall-janela/tempos.log` (milissegundos desde o fim da sua fala).

## Se algo der errado

- **"HTTP 429 ... quota"**: acabou a cota grátis do dia de um modelo. Volta no dia seguinte (por volta das 5h de Brasília).
- **Pergunta em todo clique, "não consegui ler o que há ali"**: o modelo que lê a tela não respondeu (cota ou internet). É de propósito: na dúvida ele pergunta.
- **"Já cliquei nesse botão"**: ao repetir o mesmo pedido sem a tela mudar, ele pode não repetir o clique.
- **Não ouve**: confira o microfone no painel de som do Mint.

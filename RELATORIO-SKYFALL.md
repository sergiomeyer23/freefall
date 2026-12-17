# Skyfall: voz ao vivo (16/12/2026)

## O que mudou

- Escuta contínua com detecção de fim de frase no lugar do apertar e soltar. Botão e atalho de mudo.
- O áudio vai enquanto você fala; o modelo ao vivo decide e responde em voz em streaming ("Certo." assim que a ação começa).
- Dois modelos: um ao vivo planeja, outro (rápido) só acha onde clicar.
- Print com no máximo 1280 px de largura; o clique volta para a resolução real.
- Conexões reaproveitadas; log de tempo por etapa.

## Falha de segurança achada e corrigida

No Linux a trava recebia só "clicar no ponto x, y". Um botão **Enviar** foi clicado sem perguntar no teste (tela de mentira). Agora a trava sabe o que há no ponto (pelo modelo que lê a tela), nos pedidos falados e digitados; se não conseguir ler, pergunta. O cartão mostra o alvo.

Limite: depende de o modelo ler certo o botão. Um ícone lido errado pode passar.

A janela liga essa proteção sozinha. Quem roda só pelo terminal precisa ligar `FREEFALL_READ_CLICK_TARGETS=1`.

## Tempos medidos (fim da fala até o resultado)

Poucas medidas (2 a 3 por caso), numa tela de teste de 1280x800 com microfone virtual.

| Medida | Antes | Depois | Meta |
| --- | --- | --- | --- |
| Primeira ação na tela | 5,5 s | 2,0 a 2,5 s | < 2 s (**não atingida**) |
| Primeira palavra em voz | não havia | 1,1 a 1,4 s | < 1,5 s (atingida) |

Etapas depois: transcrição 0,6 a 0,8 s · planejamento ~1,0 s · print 0,02 s · achar onde clicar 1,1 a 1,4 s · clique 0,002 s.

"Antes" foi medido com o código antigo de transcrição e pedido por texto, usando `gemini-3.5-flash-lite` (a cota diária do modelo usado no dia a dia tinha acabado).

## O que ainda perde

- Achar onde clicar é a maior etapa; no plano grátis do Google não há folga para cortar mais.
- Pedidos digitados ganharam uma leitura extra por clique (cerca de 1 s).
- Repetir o mesmo pedido sem a tela mudar: nas 2 repetições do teste ele respondeu que já tinha clicado.
- Não testado: a sua área de trabalho real, microfone físico, mais de um monitor, escala diferente de 100%.

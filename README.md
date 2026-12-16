# Skyfall

Agente de voz e tela para Linux. Tu fala, ele clica e digita por ti.

O Skyfall é um fork do [FreeFall](https://github.com/walidboulanouar/freefall), a alternativa open source ao Skydive da OpenAI. O FreeFall nasceu para macOS: no Linux, o cliente existia, mas o modo Drive, que é o agente controlar mouse e teclado de verdade, estava desligado no código, e não havia comando por voz. O Skyfall liga essas duas coisas no Linux.

## O que muda em relação ao FreeFall

- **Modo Drive no Linux (X11)**, com consentimento explícito no terminal: flag `--drive-consent`, terminal interativo e a palavra `drive` digitada depois de ler o aviso do que será compartilhado. Sem isso, o Drive continua recusado.
- **Confirmações interativas**: ação perigosa, como enviar, deletar ou digitar credencial, pergunta `y/n` no terminal e nega sozinha se ninguém responder em 60 segundos.
- **Parada segura**: Esc duas vezes para tudo e solta qualquer tecla ou botão que o agente estiver segurando.
- **Comando por voz push-to-talk**: com `--voice`, Enter começa a gravar, Enter para e envia. A gravação usa ferramenta do próprio sistema (`pw-record`, `parecord` ou `arecord`) e a transcrição usa o speech-to-text configurado no cérebro, o mesmo caminho do app para Mac. A transcrição aparece no terminal antes de qualquer ação perigosa, e voz não pula nenhuma trava.

O cérebro continua o mesmo: qualquer modelo serve, OpenAI, Anthropic, Gemini, OpenRouter ou um modelo local via Ollama. Com modelo local e whisper-local, nem a tela nem a voz saem da máquina.

## Limites honestos

- Só X11 por enquanto. No Wayland o Drive continua recusado de propósito, porque o backend de lá ainda não rastreia tecla e botão segurado para soltar na parada.
- Voz é push-to-talk, um pedido por vez. Sem palavra de ativação, sem escuta contínua, sem modo Live.
- A velocidade é a da API do modelo: segundos por ação, não os 300 cliques por minuto do demo da OpenAI.
- Projeto novo, em teste. Começa em dry-run, usa chave de API com limite de gasto e não desliga as confirmações.

## Como rodar

Testado como alvo no Linux Mint com Cinnamon em sessão X11. O roteiro completo, com dependências, compilação e o primeiro teste controlado, está em `INSTRUCOES-MINT.md`.

## Licença e crédito

MIT, igual ao projeto original. O FreeFall é de Walid Boulanouar e contribuidores; o Skyfall mantém o crédito e foca em fazer o Linux funcionar de verdade, com voz.

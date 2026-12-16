# Skyfall no Linux Mint: modo Drive com consentimento e comando por voz

O Skyfall é o fork do FreeFall focado em Linux com comando por voz: tu fala, ele clica e digita por ti. Fork preparado em 16/12/2026, branch `linux-drive-consent`, sobre o commit `e927745` do repositório `walidboulanouar/freefall`. O fork público já existe em `sergiomeyer23/freefall`; a publicação desta branch aguarda a decisão sobre a base, registrada na conversa de 16/12.

O que o fork muda: o cliente Linux passa a aceitar o modo Drive (o agente clica e digita de verdade) com três travas, nesta ordem:

1. Flag explícita `--drive-consent` na linha de comando.
2. Terminal interativo: se o stdin for pipe ou script, recusa mesmo com a flag.
3. Tu digita a palavra `drive` no terminal, depois de ler o aviso do que será compartilhado.

Sem qualquer uma das três, o Drive continua recusado como no original. Ação perigosa (enviar, deletar, pagar, digitar credencial) pergunta `y/n` no mesmo terminal e nega sozinha se tu não responder em 60 segundos. Esc duas vezes para tudo e solta qualquer tecla ou botão que o agente estiver segurando.

E agora tem comando por voz, push-to-talk: com `--voice`, tu aperta Enter, fala o pedido, aperta Enter de novo pra enviar. O cliente grava pelo microfone com uma ferramenta do próprio Mint (`pw-record`, `parecord` ou `arecord`, a primeira que existir), manda o áudio pro cérebro e ele transcreve com o speech-to-text configurado, o mesmo caminho que o app do Mac usa. A transcrição aparece no terminal como `heard: ...` assim que a tarefa começa. Consentimento e confirmações não mudam nada com voz.

Limites honestos:

- **Só X11.** No Wayland o Drive continua recusado de propósito: o backend de lá não rastreia tecla/botão segurado pra soltar na parada. Mint com Cinnamon roda X11 por padrão, então tu está no caminho certo.
- **Voz é push-to-talk, não conversa.** Sem wake word, sem escuta contínua, sem o modo Live do Skydive: um pedido falado por execução, igual ao `--text`. A transcrição aparece quando a tarefa começa a ser planejada, não antes: se tu falar errado, o freio é Esc duas vezes, e ação perigosa continua pedindo `y/n`. Qualidade e latência dependem do speech-to-text configurado.
- **Velocidade de API.** Cada ação leva segundos. Não é os 300 cliques por minuto do demo da OpenAI.
- **Código nunca compilado.** Foi escrito e revisado estaticamente numa VM sem toolchain Rust. O primeiro `cargo test` aí no Mint é a prova real. Se der erro de compilação, me manda a saída que eu corrijo.

## 1. Confirmar a sessão X11

```bash
echo $XDG_SESSION_TYPE
```

Tem que responder `x11`. Se responder `wayland`, encerra a sessão e, na tela de login, escolhe a sessão Cinnamon comum (não a experimental Wayland).

## 2. Dependências no Mint

```bash
sudo apt update
sudo apt install build-essential curl git python3-venv at-spi2-core
```

Pra voz, um gravador de microfone. O Mint já costuma ter o PipeWire, então confere antes de instalar qualquer coisa:

```bash
which pw-record parecord arecord
```

Se nenhum aparecer, instala um: `sudo apt install pipewire` (traz o `pw-record`) ou `sudo apt install alsa-utils` (traz o `arecord`). Testa o microfone fora do FreeFall primeiro, gravando 3 segundos e ouvindo, ou pelo painel de som do Mint: se o sistema não ouve, o FreeFall também não.

Rust pelo rustup, na versão que o próprio projeto fixa no Makefile:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
rustup toolchain install 1.98.1
rustup default 1.98.1
```

## 3. Pegar o código com o fork

Jeito simples: copiar a pasta já preparada (`freefall-test`, branch `linux-drive-consent`) pra tua máquina.

Jeito pelo patch, num clone novo:

```bash
git clone https://github.com/walidboulanouar/freefall
cd freefall
git checkout e927745
git checkout -b linux-drive-consent
git am /caminho/para/freefall-linux-drive-consent.patch
```

Os commits estão com autor provisório ("Muse (fork local do Gabriel)"). Se um dia for publicar, troca o autor antes.

## 4. Compilar e rodar os testes

```bash
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-client-core -p freefall-linux
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-linux --release
```

O binário sai em `clients/target/release/freefall-linux`. Os testes incluem os novos: consentimento recusado sem flag, sem terminal e sem a palavra `drive`; confirmação negada sem resposta; tecla segurada pelo agente fora da trava de modificador; `--voice` recusado junto com `--text` e sem terminal; áudio de voz enviado em pedaços de 40 ms seguidos do fim de áudio; escolha do gravador e corte da gravação no limite.

## 5. Cérebro Python

O `scripts/install.sh` do projeto é só pra macOS. No Mint é manual:

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/freefall doctor
```

Chave do modelo, com limite de gasto configurado no painel do provedor antes:

```bash
export OPENROUTER_API_KEY="tua-chave-aqui"
```

Troca o provedor se preferir: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` ou `GEMINI_API_KEY`. O modelo precisa enxergar imagem, porque ele recebe a captura da tela. Alternativa sem custo por uso: modelo local com visão via Ollama, sabendo que qualidade e velocidade caem.

Pra voz, o cérebro precisa de um speech-to-text. O padrão é `openai:gpt-4o-mini-transcribe`, que usa `OPENAI_API_KEY`. Se tua chave for do Gemini, sobe o cérebro com `--stt gemini:<modelo>` e `GEMINI_API_KEY` exportada. E passa `--stt-language pt` pra transcrição e o planejador saberem que tu fala português. Pra voz nunca sair da máquina, `--stt whisper-local` com um servidor Whisper local, como o README do projeto explica: mais trabalho de instalar, privacidade total do áudio.

## 6. Checklist de segurança antes do primeiro teste

- [ ] Fecha e-mail, banco, WhatsApp Web e qualquer janela com dado sensível. No modo Drive sem `--private`, o modelo vê a tela inteira.
- [ ] Chave de API com limite de gasto baixo no provedor.
- [ ] Janela descartável aberta (editor de texto vazio, o `xed` do Mint serve).
- [ ] Mão no teclado: Esc duas vezes é o freio.
- [ ] Nunca desliga as confirmações. Não existe flag pra isso no cliente, e é de propósito.
- [ ] Voz: sabe pra onde o áudio vai. Antes de abrir o microfone, o cliente imprime se a transcrição é local ou se a gravação vai pro provedor de speech-to-text configurado no cérebro. Se não for o que tu quer, Ctrl+C antes do primeiro Enter e ajusta o `--stt` do cérebro. O microfone só grava entre os dois Enters, no máximo 60 segundos, e o áudio fica só na memória, sem arquivo em disco.

## 7. Roteiro do primeiro teste

São dois terminais na pasta do projeto.

**Terminal 1, o cérebro:**

```bash
.venv/bin/freefall serve --provider openrouter:google/gemini-3.1-flash-lite
```

Troca o modelo pelo que tu tiver chave. Ele escuta em `ws://127.0.0.1:8765`, só na tua máquina.

**Passo A, dry-run primeiro.** Ele captura a tela e planeja, mas não clica em nada:

```bash
clients/target/release/freefall-linux --mode dry-run --text "click in the middle of the text editor window" --seconds 60
```

Confere se o plano faz sentido: coordenadas dentro da janela do editor.

**Passo B, um clique só.** Com o editor vazio em foco:

```bash
clients/target/release/freefall-linux --mode drive --drive-consent --text "click in the middle of the empty text editor window" --seconds 60
```

Ele mostra o aviso do que será compartilhado e pede pra digitar `drive`. Digita, aperta Enter e observa: o clique tem que cair dentro da janela do editor, e o cursor de texto tem que aparecer lá. Prova 1 de 3.

**Passo C, freio.** Repete o comando do passo B com uma tarefa mais longa, por exemplo digitar um parágrafo, e no meio aperta **Esc duas vezes** rápido. Tem que parar na hora e imprimir `stopped: Esc pressed twice`. Prova 2 de 3.

**Passo D, confirmação.** Escreve qualquer texto no editor, depois pede:

```bash
clients/target/release/freefall-linux --mode drive --drive-consent --text "select all the text and delete it" --seconds 60
```

A trava de segurança do cérebro deve perguntar no terminal antes de deletar. Responde `n` na primeira vez: nada pode ser apagado. Repete e responde `y`: aí sim apaga. Prova 3 de 3. Se a pergunta não aparecer, para e me avisa, não força uma ação mais perigosa pra testar.

**Extra, tecla segurada.** Pede `hold ctrl`, espera ele segurar, aperta Esc duas vezes e digita uma letra qualquer no editor. Se a letra sair normal, o Ctrl foi solto na parada.

**Passo E, voz em dry-run.** Só depois dos passos A a D. Sobe o cérebro com speech-to-text e português, por exemplo:

```bash
.venv/bin/freefall serve --provider openrouter:google/gemini-3.1-flash-lite --stt-language pt
```

Isso usa o speech-to-text padrão da OpenAI, então `OPENAI_API_KEY` precisa estar exportada; senão troca o `--stt` como na seção 5. Aí, no outro terminal:

```bash
clients/target/release/freefall-linux --mode dry-run --voice --seconds 120
```

Ele imprime pra onde a voz vai e pede Enter. Aperta Enter, fala um pedido inofensivo, tipo "clica no meio da janela do editor de texto", e aperta Enter de novo. Confere três coisas: a linha `heard: ...` mostra o que tu falou, o plano faz sentido e nada foi clicado de verdade, porque é dry-run. Se aparecer erro de áudio, ele termina na hora com o motivo, sem esperar o tempo todo.

**Passo F, clique controlado por voz.** Com o editor vazio em foco:

```bash
clients/target/release/freefall-linux --mode drive --drive-consent --voice --seconds 120
```

Digita `drive` no consentimento, depois Enter, fala "clica no meio da janela do editor de texto vazia", Enter de novo. O clique tem que cair dentro do editor, igual ao passo B, só que pedido falando. Repete pedindo pra selecionar e deletar um texto qualquer: a confirmação `y/n` tem que aparecer no terminal do mesmo jeito. Voz não pula nenhuma trava.

## 8. Se algo der errado

- Erro de compilação: me manda a saída completa do `cargo test` ou do `cargo build`.
- `drive consent needs a person at an interactive terminal`: tu rodou com pipe, redirecionamento ou de dentro de script. Roda direto no terminal.
- `drive mode on Wayland is not enabled yet`: sessão Wayland. Volta pro passo 1.
- Clique fora do lugar: anota onde caiu e onde devia cair, com a resolução da tela e se há mais de um monitor ou escala diferente de 100%. Coordenada com escala é o bug mais provável num código que nunca rodou em desktop real.
- Agente não para: fecha o terminal do cliente. O processo morre e solta tudo.
- `no microphone recorder found`: nenhum dos três gravadores existe. Volta pra seção 2 e instala um, ou força um com `--voice-tool arecord`.
- `recording too short` ou `No speech heard`: microfone mudo, volume zero ou ferramenta gravando do dispositivo errado. Testa o microfone no painel de som do Mint e tenta outro gravador com `--voice-tool`.
- `Voice needs an API key`: o speech-to-text do cérebro está sem chave. Exporta a chave do provedor do `--stt` ou troca o `--stt` pra um provedor que tu já tem chave.
- Transcrição errada ou em outro idioma: confere se o cérebro subiu com `--stt-language pt` e fala mais perto do microfone, frases curtas e diretas.

## O que continua faltando depois disso

Conversa contínua tipo Live e wake word, resposta falada do agente no Linux, Drive no Wayland (rastrear tecla/botão segurado no backend do portal), teste em desktop real com as correções que ele revelar, e qualquer publicação do fork, que é decisão tua.

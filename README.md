# The Morning Paper Radio

Rádio em lote, em inglês, gerada **manualmente**: cada edição nasce quando você
aperta **Run Workflow** no GitHub Actions e escolhe a edição. Nada roda sozinho
— não há agendamento nem disparo por push.

## Edições e programação longa

| Edição | Meta | Conteúdo |
|---|---|---|
| Manhã (`manha`) | ~2h | "Good morning, New York" com fala motivacional, 2 músicas, manchetes, clima, intervalo (propaganda + chamada NBA de Natal), 1 música, The Koreas, NotebookLM Notícias, intervalo (NFL de Natal), 3 músicas, ciência, clima parte 2, intervalo (chamadas), 1 música, tecnologia e IA, 2 músicas, esportes, NotebookLM Esportes, mundo e economia, 5 músicas, encerramento |
| Tarde (`tarde`) | ~2h | Abertura, músicas, manchetes, clima, The Koreas, economia, NotebookLM Esportes, ciência, tecnologia, esportes, NotebookLM Notícias, programa especial, encerramento |
| Noite (`noite`) | ~3h | Abertura, blocos longos de música country, The Koreas, clima, esportes, NotebookLM Esportes, economia, ciência, NotebookLM Notícias, tecnologia, manchetes, programa especial, encerramento |

Tolerância de ±5 minutos por edição. Se faltar duração (pasta do NotebookLM
vazia, episódio curto ou bloco que falhou), o programa completa com músicas
inteiras antes do encerramento. Nada já gerado é cortado.

## Como gerar uma edição

1. Aba **Actions** do repositório → **Gerar programa de rádio** → **Run workflow**.
2. Escolha a edição: `manha`, `tarde` ou `noite`.
3. Ao terminar, o programa é publicado na branch `gh-pages` (site da rádio) e
   enviado ao Telegram em partes de 60 minutos, se os segredos estiverem
   configurados (`GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`).

## De onde vem cada bloco

- **Notícias e esportes frescos:** feeds RSS de `config.json` (43 fontes:
  mundo, esportes, Coreias, tecnologia e ciência), com roteiro e voz do Gemini
  (reserva: Edge TTS). Regra editorial: o RSS diz *o que aconteceu*.
- **Clima:** Open-Meteo, 24 cidades em rotação.
- **Músicas:** pasta `musicas/` (country clássico). Rotação sem repetição até
  esgotar o acervo, sem repetir artista em sequência (distância mínima de 4
  faixas, no máximo 2 por artista em cada edição). Blocos longos tocam a faixa
  inteira; intervalos entre notícias usam corte de ~170s com vinheta.
- **Intervalos comerciais:** blocos `intervalo` no `config.json`, com
  propaganda fictícia da própria rádio (sem marcas reais nem preços) e
  chamadas — na manhã, os jogos de Natal da NBA e da NFL (25/12/2026, horários
  ET). O roteiro recebe a data de hoje e só anuncia os jogos se a data ainda
  não tiver passado; depois disso, o intervalo vira chamada dos próximos blocos.
- **Programas pré-gerados no NotebookLM:** pastas `pre/noticias/`,
  `pre/esportes/` e `pre/programas/` (a pasta `pre/pregacao/` continua no
  repositório, fora da grade da manhã definida em 2026-12-24).
  Regra editorial: o NotebookLM explica *por que importa* — aprofundamento e
  contexto, sem repetir as manchetes do dia. Pasta vazia = bloco pulado, sem
  erro, e a duração é compensada com música.

## Gerando episódios no NotebookLM

Frequência sugerida: Notícias 3×/semana, Esportes 2×/semana, um tema principal
por episódio, com 2–3 fontes sobre o mesmo tema. Duração-alvo: Notícias
12–16 min, Esportes 10–14 min. Salve o áudio na pasta correspondente com nome
`AAAA-MM-DD-tema.mp3` (ex.: `2026-12-24-korea-summit.mp3`).

Modelo de prompt:

> Create an audio episode in clear, journalistic English for a radio program.
> Use only the sources provided. Do not invent facts, numbers, dates, names or
> quotes; if something is not in the sources, say there is not enough
> information instead of speculating. Do not repeat today's headlines — focus
> on context and why this matters. Attribute important claims to their sources
> ("according to..."). Separate facts from interpretation. Avoid opinion and
> sensationalist language. Structure: short opening presenting the theme and
> why it matters today, background, main points from the sources, what to watch
> next, short closing back to the program. For sports: no scores or results
> from today — context, history, tactics and behind the scenes only.

Cada pasta `pre/*/` tem um README com o passo a passo dela.

## Estrutura

- `radio.py` — gerador do programa (coleta, roteiros, voz, música, publicação).
- `config.json` — fontes, cidades, grades das edições, metas de duração.
- `.github/workflows/radio.yml` — workflow **manual** (`workflow_dispatch`).
- `musicas/` — acervo musical. `pre/` — programas pré-gravados.
- `docs/` — página do player. `tests/` — testes automatizados (rodam no
  workflow antes da geração).

## Time de desenvolvimento

O projeto é organizado em 4 setores, cada um com um papel criador e um revisor:
Programação e Grade (Arquiteto da Grade / Auditor de Ritmo), Músicas e
Pré-gravados (Curador Musical / Guardião do Acervo), Notícias e Esportes
(Editor de Fontes / Roteirista NotebookLM) e Código e Workflow Manual
(Engenheiro do Repositório / Testador do Run Workflow).

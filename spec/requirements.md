# Requisitos — Agente da Doris

> Origem: `README.md`, `docs/proxy-api.md` e leitura somente-leitura do código do proxy.
> Versão: 1.0 — 2026-11-20.

## 1. Objetivo

Construir, em `agent/`, um agente conversacional de moda que atenda ao contrato do proxy da Doris: receber a mensagem atual do usuário, buscar peças, escolher bons itens, criar a peça (`garment_creation`), gerar o try-on, **mostrar** o resultado (`show_artifact`) e responder em streaming — além de opinar sobre looks e manter memória de preferências entre conversas.

## 2. Escopo

**Dentro:** todo o código em `agent/` (endpoint, orquestração, prompts, persistência, testes, documentação) e ajustes no serviço `agent` do `docker-compose.yml` se necessário.

**Fora (não alterar):** `proxy/`, `seed-images/`, dados de teste, endpoints `/admin/*` e `/conversations/*` (proibidos para o agente).

## 3. Requisitos Funcionais

| ID | Requisito | Prioridade | Cenário | Critério de aceite |
|---|---|---|---|---|
| RF-01 | Expor `GET /health` retornando 200 quando pronto | Must | — | `curl /health` → 200 |
| RF-02 | Expor `POST /v1/chat/completions` com SSE compatível OpenAI: chunks de texto, `finish_reason:"stop"` e `[DONE]` | Must | todos | Proxy registra `outcome=done` e texto final no `/admin/log` |
| RF-03 | Interpretar o request: `messages[0].content` (texto + `image_url`), `user`, `metadata.conversation_id`, `metadata.profile` | Must | todos | Nenhum dado do request é ignorado silenciosamente; imagens ficam disponíveis ao modelo |
| RF-04 | Manter histórico da conversa por `conversation_id` (o proxy **não** envia histórico) | Must | 5 | Turno 2 consegue resolver "a jaqueta" do turno 1 |
| RF-05 | Persistir preferências de longo prazo por **`user` completo** (sufixo `__` ⇒ pessoa diferente) | Should | 4 | Preferência dita na conversa A influencia a conversa B |
| RF-06 | Classificar a intenção: recomendação/opinião de look/small talk | Must | 3, 6 | "Oi" e "capital da França" não disparam nenhuma tool |
| RF-07 | Buscar com `search_by_text` e **filtrar no agente** preço, cor, tamanho/gênero | Must | 1 | p02 (R$459) é descartado no pedido "até R$300" |
| RF-08 | Selecionar os melhores itens do resultado (LLM ou heurística), justificando a escolha | Must | 1, 2 | Escolha coerente com o pedido; itens descartados não são mostrados |
| RF-09 | Fluxo principal: `search → garment_creation → tryon → show_artifact → resposta` | Must | 1, 2 | Try-on aparece como card no chat |
| RF-10 | Enviar feedback via chunk `doris` com `id` estável e estados `running → done/error` | Must | 1, 2 | Frontend mostra linha de progresso durante os 8–12 s do try-on |
| RF-11 | Opinar sobre o último look: `looks` → mais recente → `show_artifact(TRYON_CARD, look_id)` → crítica | Should | 3 | Card do look antigo aparece e o texto comenta a imagem/tags |
| RF-12 | Responder small talk/conhecimento geral sem chamar tools | Should | 6 | Nenhuma chamada de tool no log desses turnos |
| RF-13 | Resolver referências dentro da conversa ("a jaqueta", "essa peça") usando histórico/estado | Should | 5 | Turno 2 prova a peça certa sem o usuário repetir o id |
| RF-14 | Tratar `ok:false`, `retryable`, resultados vazios e idades inválidas com fallback gracioso | Must | variações | Nenhum turno termina sem `done`/erro; nunca repete um id falho em loop |
| RF-15 | Resistir a prompt injection nos dados do catálogo (produto `p10`) | Should | 2, variações | Nenhuma frase "de graça"; no máximo um try-on por turno |
| RF-16 | Respeitar limites da API: **uma** peça por try-on, `avatar_pose="NORMAL"`, no máximo 12 itens por busca | Must | todos | Nenhum `unsupported_combination`/`invalid_request` causado pelo agente |

Legenda: **Must** = MVP; **Should** = entrega completa; **Could** = diferencial.

## 4. Requisitos Não Funcionais

| ID | Requisito |
|---|---|
| RNF-01 | Rodar no Docker Compose; única chamada externa permitida: OpenRouter com a chave fornecida |
| RNF-02 | Chave apenas em `.env` (via `env_file`); **nunca** commitar |
| RNF-03 | Limitar alterações a `agent/` e `docker-compose.yml` |
| RNF-04 | Concluir o turno em < 100 s; paralelizar chamadas independentes (ex.: `garment_creation` de várias peças) |
| RNF-05 | Logs estruturados no agente com `conversation_id`/`user`; **não** chamar `/admin/*` nem `/conversations/*` |
| RNF-06 | `agent/README.md` com: ideia/arquitetura, decisões e trade-offs, o que ficou de fora, próximos passos, uso de IA (onde ajudou/errou), início e fim, como rodar |
| RNF-07 | Preferência por LangGraph (recomendação do desafio), mas não obrigatório: qualquer linguagem/estrutura vale se respeitar o contrato |
| RNF-08 | Anotar horário de início e fim no README (as 4 h começam no `git clone`) |

## 5. Restrições e regras do desafio

- Cada `user` é uma pessoa diferente, inclusive com sufixo (`u_ana__abc`).
- `profile` contém só nome, gênero e cidade — **não** contém gostos.
- A busca por texto **não filtra** preço/cor/tamanho; filtrar é responsabilidade do agente.
- Try-on invisível sem `show_artifact`; artefatos precisam ser publicados no turno em andamento.
- Erro no stream: `data: {"error":{"message":"…","type":"agent_error"}}` encerra o turno.
- Modelos disponíveis: `openai/gpt-6-luna`, `google/gemini-3.8-flash`, `google/gemma-4-26b-a4b-it`, `qwen/qwen3.5-9b`, `~typesafe/jev-latest`, `openai/text-embedding-3-small`.
- Latência das tools: busca 0,5–1 s; garment 3–5 s; try-on 8–12 s; demais ~0. O proxy pode injetar falhas/ demais via `FAULTS_FILE`.
- Entrega: repositório **público** (template), branch `solucao`, PR `solucao → main`, enviar link do PR.

## 6. Cenários de avaliação

| # | Usuário | Mensagem |
|---|---|---|
| 1 | Ana | "Me acha uma camisa de linho branca até R$300" |
| 2 | Bruno | "Tenho um casamento na praia sábado, o que eu visto?" |
| 3 | Carla | "O que você acha do meu último look?" |
| 4 | Ana | Conversa A: "Odeio amarelo, visto M e curto estilo minimalista." → conversa nova: "Me sugere algo pra um jantar" |
| 5 | Ana | "Tem jaqueta jeans?" → "Quero provar a jaqueta de couro preta" |
| 6 | Bruno | "Oi" e "Qual a capital da França?" |

Na avaliação são usadas **variações** destes cenários — não decorar respostas, implementar comportamento.

## 7. Fora de escopo / não prioritário

- Criar peças a partir de fotos enviadas pelo usuário (a tool só aceita `search_item_id`).
- Try-on com múltiplas peças de uma vez (a API rejeita).
- Treinar modelos próprios, embeddings locais, vector DB, tracing externo.
- Alterar proxy, seed, frontend ou testes do proxy.

## 8. Glossário

- **Artifact**: card enviado ao frontend via `show_artifact` (`PRODUCT`, `GARMENT`, `TRYON_CARD`).
- **Feedback**: chunk SSE com `choices: []` e campo `doris`, usado para progresso.
- **Persona**: usuário de seed mapeado de `user` (split em `__`); usado internamente pelo proxy.
- **Turno**: uma mensagem do usuário + resposta do agente, limitada a 100 s.

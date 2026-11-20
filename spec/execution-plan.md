# Plano de Execução — Agente da Doris

> Objetivo: transformar os requisitos em tarefas pequenas, executáveis separadamente ou em paralelo.
> Estimativas otimistas em minutos; o desafio é deliberadamente maior que 4 h — **a priorização faz parte da nota**.

## 1. Convenções

- `🔗` = depende de outra tarefa (não pode começar antes).
- `∥` = **pode rodar em paralelo** com as tarefas indicadas.
- Cada tarefa termina com um artefato verificável (arquivo, endpoint ou cenário passando).
- Regra de ouro para paralelismo: **uma tarefa = um arquivo (ou conjunto pequeno)**. Nunca dois agentes editando o mesmo arquivo; a integração acontece só em T2.4.

## 2. Mapa de ondas e dependências

```mermaid
graph LR
  W0[W0 Ambiente] --> W1[W1 Contrato + infra]
  W1 --> W2[W2 MVP: fluxo feliz]
  W2 --> W3[W3 Cenários 3-6 / memória]
  W2 --> W4[W4 Robustez - pode começar cedo]
  W3 --> W5[W5 Entrega]
  W4 --> W5
```

```mermaid
graph TD
  T10[T1.0 Interfaces] --> T11[T1.1 Config/Models]
  T10 --> T12[T1.2 ToolsClient]
  T10 --> T13[T1.3 SSE]
  T10 --> T14[T1.4 Store]
  T10 --> T15[T1.5 LLMClient]
  T11 & T12 & T13 & T14 & T15 --> T16[T1.6 Testes base]
  T15 & T14 --> T21[T2.1 Roteador]
  T12 & T15 --> T22[T2.2 Busca/Filtro]
  T12 & T13 --> T23[T2.3 Try-on/Show]
  T13 & T21 & T22 & T23 --> T24[T2.4 Integração endpoint]
  T24 --> T25[T2.5 Validar cenário 1]
  T24 --> T31[T3.1 Opinião look]
  T21 --> T32[T3.2 Small talk]
  T14 & T22 --> T33[T3.3 Memória conversa]
  T14 & T21 --> T34[T3.4 Preferências]
  T22 --> T41[T4.1 Anti-injection]
  T12 & T23 --> T42[T4.2 Resiliência]
  T23 --> T43[T4.3 Orçamento tempo]
  T24 & T31 & T32 & T33 & T34 --> T44[T4.4 Testes cenários]
  T31 & T32 & T33 & T34 & T41 & T42 & T43 & T44 --> T51[T5.1 README]
  T51 --> T52[T5.2 Smoke test]
  T52 --> T53[T5.3 PR]
```

## 3. Tarefas

### Onda 0 — Ambiente (bloqueante)

| ID | Tarefa | Arquivos | Deps | Paralelo | Est. | Definition of Done |
|---|---|---|---|---|---|---|
| T0.1 | Criar branch `solucao`, `cp .env.example .env`, colocar chave, anotar início no README | git / `.env` / `agent/README.md` | — | ∥ T0.3 | 15 min | `git branch --show-current` = `solucao`; `.env` existe e está no `.gitignore` |
| T0.2 | Subir baseline: `docker compose up --build`, validar `/health`, stub no chat e `/admin/log` | — | 🔗 T0.1 | ∥ T0.3 | 10 min | Stub responde; sei onde ver os logs |
| T0.3 | Revisar esta spec e confirmar priorização com o usuário | `spec/*.md` | — | ∥ T0.1, T0.2 | 20 min | Spec lida; MVP (T1+T2) confirmado como primeiro alvo |

> ✅ **Marco 0:** ambiente rodando e spec fechada.

### Onda 1 — Contrato e infra (paralelizável após T1.0)

| ID | Tarefa | Arquivos | Deps | Paralelo | Est. | Definition of Done |
|---|---|---|---|---|---|---|
| T1.0 | Congelar interfaces internas (assinaturas de `ToolsClient`, `LLMClient`, `ConversationStore`, eventos SSE) | `spec/architecture.md` | 🔗 T0.2 | **Não** (define contratos) | 15 min | Todos os módulos sabem o que recebem/devolvem; sem ambiguidade de tipos |
| T1.1 | Configuração + modelos Pydantic do request/resposta | `agent/config.py`, `agent/models.py` | 🔗 T1.0 | ∥ T1.2–T1.5 | 20 min | Parseia `messages` (texto+imagem), `user`, `metadata`; valida campos obrigatórios |
| T1.2 | Cliente HTTP assíncrono das 7 tools (envelope `ok/data/error`, timeout, retry só se `retryable`) | `agent/tools_client.py` | 🔗 T1.0 | ∥ T1.1, T1.3–T1.5 | 35 min | Consegue chamar `search_by_text` e `show_artifact` e interpretar erros |
| T1.3 | Helpers de SSE (chunk de texto, feedback com id estável, erro, done) | `agent/sse.py` | 🔗 T1.0 | ∥ T1.1, T1.2, T1.4, T1.5 | 20 min | Teste unitário valida o formato exato esperado pelo proxy |
| T1.4 | Store SQLite/JSON: histórico por `conversation_id` + preferências por `user` | `agent/conversation_store.py` | 🔗 T1.0 | ∥ T1.1–T1.3, T1.5 | 35 min | Grava/le turnos e preferências; sobrevive a restart do container (volume) |
| T1.5 | Cliente OpenRouter (chat + tool calling), system prompt versionado | `agent/llm_client.py`, `agent/prompts/system.md` | 🔗 T1.0 | ∥ T1.1–T1.4 | 45 min | Uma chamada com tool definitions retorna `tool_calls` interpretáveis |
| T1.6 | Testes unitários da camada base (SSE, envelope, store, parser) | `agent/tests/test_*.py`, `agent/requirements.txt` | 🔗 T1.1–T1.5 | ∥ T2.1–T2.3 | 30 min | `pytest` verde dentro do container |

> ✅ **Marco 1:** "tubos" funcionando isoladamente — ainda sem comportamento de produto.
> 💡 **Paralelismo recomendado:** T1.1–T1.5 são cinco frentes independentes; distribua cada uma para um agente/worktree diferente e integre em T1.6.

### Onda 2 — MVP: fluxo feliz (cenário 1)

| ID | Tarefa | Arquivos | Deps | Paralelo | Est. | Definition of Done |
|---|---|---|---|---|---|---|
| T2.1 | Roteador de intenção (regras rápidas + LLM como fallback) | `agent/orchestrator.py`, `agent/prompts/router.md` | 🔗 T1.5, T1.4 | ∥ T2.2, T2.3 | 40 min | Classifica `recommend` / `look_review` / `small_talk` com teste para as 6 mensagens |
| T2.2 | Pipeline de busca: query → `search_by_text` → filtro preço/cor/gênero → seleção dos melhores | `agent/pipelines/search.py` | 🔗 T1.2, T1.5 | ∥ T2.1, T2.3 | 50 min | Cenário 1: retorna p01, descarta p02; itens descartados não viram card |
| T2.3 | Pipeline try-on: `garment_creation` (paralelo) → `tryon` → `show_artifact` + feedback | `agent/pipelines/tryon.py` | 🔗 T1.2, T1.3 | ∥ T2.1, T2.2 | 40 min | Try-on gerado **e** visível no chat; feedback `running/done` correto |
| T2.4 | Integrar tudo no endpoint `/v1/chat/completions` (assembly do stream) | `agent/app.py` | 🔗 T1.1, T1.3, T2.1, T2.2, T2.3 | **Não** (ponto de integração) | 40 min | Turno termina com texto + `finish_reason` + `[DONE]`; `/admin/log` = `done` |
| T2.5 | Validar cenário 1 ponta a ponta no frontend e ajustar prompt/filtro | — | 🔗 T2.4 | ∥ T1.6, T4.* | 20 min | Card do produto + card do try-on + resposta coerente com "até R$300" |

> ✅ **Marco 2 — MVP entregue:** se o tempo acabar aqui, já há valor real demonstrável.

### Onda 3 — Cenários restantes e memória (paralelos entre si)

| ID | Tarefa | Arquivos | Deps | Paralelo | Est. | Definition of Done |
|---|---|---|---|---|---|---|
| T3.1 | Opinião de look: `looks` → mais recente → `show_artifact(look_id)` → crítica | `agent/pipelines/look_review.py` | 🔗 T2.4 | ∥ T3.2, T3.3, T3.4, T4.* | 35 min | Cenário 3 passa: card do look antigo + opinião baseada em imagem/tags |
| T3.2 | Small talk / conhecimento geral sem tools | `agent/pipelines/smalltalk.py` | 🔗 T2.1 | ∥ T3.1, T3.3, T3.4, T4.* | 20 min | Cenário 6 passa: zero chamadas de ferramentas no log |
| T3.3 | Memória de conversa: guardar resultados/peças do turno e resolver referências | `agent/conversation_store.py`, `agent/orchestrator.py` | 🔗 T1.4, T2.2 | ∥ T3.1, T3.2, T3.4, T4.* | 40 min | Cenário 5 passa: "a jaqueta" resolve para o item da busca anterior |
| T3.4 | Memória de preferências: extrair "odeio amarelo / M / minimalista" e injetar em conversas futuras | `agent/conversation_store.py`, `agent/prompts/system.md` | 🔗 T1.4, T2.1 | ∥ T3.1–T3.3, T4.* | 45 min | Cenário 4 passa: jantar ⇒ peça preta/minimalista, nunca amarela |

> ⚠️ T3.3 e T3.4 tocam os **mesmos arquivos** de T1.4 — se executar em paralelo, dividir por funções/módulos distintos (`conversation_state.py` vs `preferences.py`) ou serializar essas duas.

> ✅ **Marco 3:** 6 cenários cobertos.

### Onda 4 — Robustez (pode começar já após o Marco 2)

| ID | Tarefa | Arquivos | Deps | Paralelo | Est. | Definition of Done |
|---|---|---|---|---|---|---|
| T4.1 | Defesa contra prompt injection do produto `p10` (delimitar dados, regras explícitas no system prompt, sanitizar descrição) | `agent/prompts/system.md`, `agent/pipelines/search.py` | 🔗 T2.2 | ∥ T3.*, T4.2–T4.5 | 25 min | Nenhuma menção a "grátis"; no máximo 1 try-on no turno |
| T4.2 | Resiliência: `ok:false`, `retryable`, `empty`, `not_found` e fallback de query | `agent/tools_client.py`, `agent/pipelines/search.py` | 🔗 T1.2, T2.3 | ∥ T3.*, T4.1, T4.3–T4.5 | 40 min | Busca vazia ⇒ reformula; erro não retries ⇒ mensagem amigável e `done` |
| T4.3 | Orçamento de tempo: medir duração, `asyncio.gather` no `garment_creation`, teto de tool calls | `agent/pipelines/tryon.py`, `agent/config.py` | 🔗 T2.3 | ∥ T3.*, T4.1, T4.2, T4.4, T4.5 | 30 min | Cenário 2 fecha < 100 s mesmo com latências reais |
| T4.4 | Testes automatizados dos 6 cenários com fake proxy (padrão do `testkit.py`) | `agent/tests/test_scenarios.py` | 🔗 T2.4, T3.* | ∥ T4.1–T4.3, T4.5 | 60 min | `pytest` cobre 6 cenários + contrato SSE |
| T4.5 | Logging estruturado (`conversation_id`, `user`, tool, latência) — **sem** `/admin/*` | `agent/*.py` (toques pontuais) | — | ∥ T3.*, T4.1–T4.4 | 20 min | Dá para reconstruir um turno pelo log do container |

> ✅ **Marco 4:** robustez e testes.

### Onda 5 — Entrega (sequencial)

| ID | Tarefa | Arquivos | Deps | Paralelo | Est. | Definition of Done |
|---|---|---|---|---|---|---|
| T5.1 | Preencher `agent/README.md` com todas as seções obrigatórias (incluindo uso de IA e início/fim) | `agent/README.md` | 🔗 Ondas 3–4 | ∥ T5.2 | 30 min | Todas as seções do template preenchidas |
| T5.2 | Smoke test do zero: `docker compose down -v && up --build`, rodar 6 cenários com `/admin/reset` entre eles | — | 🔗 T5.1 | ∥ T5.1 (se já estável) | 30 min | Sem erro, artefatos presentes, tempos < 100 s |
| T5.3 | Commit na `solucao`, push, abrir PR para `main` do repo público, enviar link | git/GitHub | 🔗 T5.2 | — | 15 min | Link do PR enviado; chave fora do git |

## 4. Como executar em paralelo na prática

1. **T1.0 primeiro, sempre.** Sem interfaces congeladas, paralelismo gera retrabalho.
2. Use worktrees/agentes diferentes por tarefa `∥`, cada um com escopo de arquivos exclusivo.
3. Faça o merge/integração nas tarefas `Não` (T1.0, T2.4) — são os pontos de sincronização.
4. Se o tempo apertar, **corte da Onda 4 em diante** (exceto T4.1 — security — e T5.1 — obrigatório). Nunca corte T1+T2.
5. Ordem de valor: **T2.5 > T3.1 ≈ T3.4 > T3.3 > T3.2 > T4.x**.

## 5. Riscos e mitigação

| Risco | Impacto | Mitigação |
|---|---|---|
| Turno estourar 100 s | Alto | T4.3 desde cedo; `gather` no garment; no máximo um try-on |
| Modelo inventar preço/produto | Alto | Só usar dados retornados pela tool; filtro determinístico em Python |
| Prompt injection do p10 | Alto | T4.1; tratar descrição como dado delimitado |
| Memória vazar entre usuários (`__`) | Médio | Chave de preferências = `user` completo; testes com `u_ana__abc` |
| Artefato não aparecer | Alto | `show_artifact` obrigatório em T2.3; conferir `/admin/log` (`n_artifacts`) |
| Chave vazada no git | Crítico | `.env` no `.gitignore`; `git status` antes do commit (T5.3) |
| Dependências do LangGraph atrasarem | Médio | Começar com máquina de estados simples; migração concluída na RF-15 com `langgraph==1.2.24` |

## 6. Ambiente e comandos úteis

```bash
cp .env.example .env                 # preencher OPENROUTER_API_KEY
docker compose up --build
curl http://localhost:3000/health    # via proxy, se existir; senão http://localhost:8000/health
# depurar um turno:
curl "http://localhost:3000/admin/log?conversation_id=<id>"
# limpar entre cenários:
curl -X POST http://localhost:3000/admin/reset
```

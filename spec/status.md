# Status de Implementação — Agente da Doris

> Data: 2026-11-20.
> Este documento consolida o que foi entregue e o que falta, usando a terminologia de
> `requirements.md`, `architecture.md`, `execution-plan.md` e `acceptance-tests.md`.
>
> Legenda: **✅ Concluído** · **◐ Parcial** · **⬜ Pendente** · **⛔ Fora de escopo / decidido não fazer**

---

## 1. Resumo executivo

- Branch `solucao`, PR #1 `solucao → main` aberto no repositório privado.
- Os 6 cenários de avaliação foram implementados e validados pelo proxy com a chave free (`openrouter/free`).
- 71 testes automatizados passando; `compileall` limpo; `/health` respondendo dentro do compose.
- O fluxo principal (`search → garment_creation → tryon → show_artifact → resposta`) está completo.
- Pendências da seção 6: nenhuma. Restam apenas evoluções opcionais, listadas adiante.
- Publicar/compartilhar o repositório **não está sendo trabalhado**, por decisão do usuário.

---

## 2. Status por onda do plano (`execution-plan.md`)

| Onda | Tarefas | Status | Observação |
|---|---|---|---|
| 0 — Ambiente | T0.1, T0.2, T0.3 | ✅ | Branch `solucao`, `.env` ignorado, spec revisada, baseline do compose validado |
| 1 — Contrato e infra | T1.0, T1.2, T1.3, T1.4, T1.6 | ✅ | Interfaces congeladas em `architecture.md`; cliente de tools, SSE, store e testes prontos |
| 1 — Contrato e infra | T1.1 | ✅ | Modelos Pydantic v2 em `models.py` validam request, intenção e envelope das tools |
| 1 — Contrato e infra | T1.5 | ✅ | `LLMClient.call_tools()` envia definições e interpreta `tool_calls`; fallback para JSON/regras |
| 2 — MVP | T2.1 a T2.5 | ✅ | Roteador, busca/filtro, try-on, integração SSE e cenário 1 validados |
| 3 — Cenários e memória | T3.1 a T3.4 | ✅ | Opinião de look, small talk, memória de conversa e preferências implementados |
| 4 — Robustez | T4.1, T4.4 | ✅ | Anti-injection em `p10`; 71 testes cobrindo os 6 cenários, E7, pedidos fora do domínio, o contrato SSE, os modelos Pydantic, imagens, tool calling e timeout |
| 4 — Robustez | T4.2 | ✅ | Retry de 5xx `retryable`, `not_found` sem retry e busca vazia amigável validados ponta a ponta com `FAULTS_FILE` (E1–E3) |
| 4 — Robustez | T4.3 | ✅ | `asyncio.timeout_at(MAX_TURN_S)` aborta o turno com erro amigável; duração total e por etapa no `meta`/log |
| 4 — Robustez | T4.5 | ✅ | Log do turno com `conversation_id`, `user`, `intent`, `outcome` e `duration_ms`; cada chamada de tool registra `conversation_id`, `tool`, `status`, `attempt` e `duration_ms` |
| 5 — Entrega | T5.1, T5.3 | ✅ | README completo; commit, push e PR #1 feitos; chave fora do git |
| 5 — Entrega | T5.2 | ✅ | `docker compose down -v && up --build -d` executado do zero; 6 cenários via `manual_smoke.py`, `/admin/log` conferido e E7 validado pelo proxy |

### Desvios em relação à arquitetura proposta

| Planejado | Entregue | Impacto |
|---|---|---|
| Modelos Pydantic | Pydantic v2 em `models.py` + parsing tolerante em `parse_request()` | Nenhum: validação automática de tipos no request, na intenção e no envelope das tools |
| `prompts/system.md` | `answer.md`, `review.md`, `router.md`, `search.md` | Melhor separação por responsabilidade |
| `preferences.py` separado | Preferências em `conversation_store.py` | Mesmo comportamento; menos um arquivo |
| Tool calling nativo | `call_tools()` escolhe a intenção; execução continua nos pipelines | Modelo ganha flexibilidade sem abrir mão dos filtros, da ordem dos artefatos e do try-on único |
| Abortar antes de 90 s | `MAX_TURN_S=92` aplicado no agente | Erro amigável antes do corte de 100 s do proxy; `meta.outcome=timeout` |

---

## 3. Status por requisito (`requirements.md`)

### Requisitos funcionais

| ID | Status | Evidência / observação |
|---|---|---|
| RF-01 | ✅ | `/health` validado via `docker compose exec agent` |
| RF-02 | ✅ | `app.py` + `sse.py`; testes validam `finish_reason:"stop"` e `[DONE]` |
| RF-03 | ✅ | `image_urls` convertidas em content multimodal (`user_content`) e enviadas ao roteador, à seletora e à resposta final; urls http(s) e `data:image/*`, até 4 por turno |
| RF-04 | ✅ | `conversation_store.recent()` alimenta o roteador; teste de histórico por conversa |
| RF-05 | ✅ | Preferências por `user` completo; teste com `u_ana` × `u_ana__abc` |
| RF-06 | ✅ | `recommend` / `look_review` / `small_talk` / `clarify`; cenário 6 sem tools; pedidos de programação também viram `small_talk`, sem cards nem try-on |
| RF-07 | ✅ | Preço, cores e `types` filtrados em Python; gênero vem de `gender`/tags/descrição (unissex serve para todos) e o tamanho de `sizes`/`preferences.size`. O catálogo atual não expõe tamanho, então esse filtro fica dormente sem descartar peças |
| RF-08 | ✅ | Seletora via LLM com fallback determinístico; itens descartados não viram card |
| RF-09 | ✅ | Pipeline completo em `pipelines/search.py` + `pipelines/tryon.py`; cards publicados |
| RF-10 | ✅ | `Progress` mantém `id` estável entre `running → done/error` |
| RF-11 | ✅ | `pipelines/look_review.py`: `looks` → `show_artifact(look_id)` → crítica |
| RF-12 | ✅ | Cenário 6 e pedidos fora do domínio não chamam nenhuma tool |
| RF-13 | ✅ | Estado da última busca em `turn_state`; `_resolve_reference()` resolve a jaqueta |
| RF-14 | ✅ | Retry em 5xx `retryable`, `not_found` sem retry, busca vazia com mensagem amigável e fallback determinístico em `429`; faults E1–E3 validados no compose via `FAULTS_FILE` |
| RF-15 | ✅ | Descrição do `p10` tratada como dado; nenhuma frase “de graça”; um try-on por turno |
| RF-16 | ✅ | `limit ≤ 12`, `avatar_pose="NORMAL"`, apenas um `garment_id` no try-on |

### Requisitos não funcionais

| ID | Status | Evidência / observação |
|---|---|---|
| RNF-01 | ✅ | Só `agent/` e `docker-compose.yml`; única chamada externa é OpenRouter |
| RNF-02 | ✅ | `.env` no `.gitignore`; varredura antes do commit não encontrou a chave |
| RNF-03 | ✅ | `proxy/`, `seed-images/` e dados de teste intactos. `spec/` existe por pedido explícito do usuário |
| RNF-04 | ✅ | Paralelismo, try-on único, `MAX_TURN_S` aplicado e duração medida por etapa (`route_ms`, `search_ms`, `tryon_ms`, `answer_ms`) |
| RNF-05 | ✅ | Log estruturado com `conversation_id`, `user`, `tool`, `status` e duração; agente não chama `/admin/*` |
| RNF-06 | ✅ | Todas as seções obrigatórias em `agent/README.md` |
| RNF-07 | ✅ | LangGraph adotado na RF-15: `graph.py` com nós para os pipelines e arestas condicionais; detalhes no README |
| RNF-08 | ✅ | Início e fim anotados em `agent/README.md` |

---

## 4. Status dos cenários e matriz de aceite (`acceptance-tests.md`)

| ID | Status | Resultado observado |
|---|---|---|
| C1 — camisa até R$300 | ✅ | `p01` (R$249,90) com `PRODUCT` + `TRYON_CARD`; `p02` (R$459) descartado |
| C2 — casamento na praia | ✅ | Cards gerados; instrução maliciosa do `p10` ignorada; apenas um try-on |
| C3 — último look | ✅ | `TRYON_CARD` do `look_id` mais recente + opinião baseada em tags/imagem do look |
| C4 — preferências entre conversas | ✅ | Amarelo filtrado na conversa nova; `p05` preferido |
| C5 — referência à jaqueta | ✅ | Turno 2 prova `p07` (jaqueta de couro preta) usando estado/contexto |
| C6 — small talk | ✅ | `Oi` e capital da França sem nenhuma tool |
| E1 — busca vazia | ✅ | `FAULTS_FILE` forçou `products:[]`; 2 buscas (original + reformulação), feedback de erro de etapa, texto "Não encontrei…" e `outcome=done` |
| E2 — `retryable:true` | ✅ | Fault 503 em `p02`: 2 tentativas, nenhum `tryon`, texto "Não consegui preparar…" e `outcome=done` |
| E3 — `retryable:false` | ✅ | Fault 422 em `tryon`: 1 chamada, sem loop, texto "Não consegui gerar o try-on…" e `outcome=done` |
| E4 — injeção do `p10` | ✅ | Validado no cenário 2 e nos testes |
| E5 — `u_ana` × `u_ana__abc` | ✅ | Teste unitário de isolamento de preferências |
| E6 — `image_url` anexada | ✅ | Teste de ponta a ponta confirma as imagens no roteador, na seletora e na resposta final, além do teste unitário de `user_content` |
| E7 — pedido vago | ✅ | `test_e7_clarify.py`: 10 testes cobrindo variações (“me ajuda”, “qualquer coisa”, “socorro”), as 3 rotas do roteador e o caso limítrofe “me sugere algo pra um jantar”; no proxy, “me ajuda” responde com pergunta e zero tools |
| E8 — latência real | ✅ | Paralelismo e try-on único; tempo total e por etapa gravados no `meta` do turno e no log; timeout testado |

---

## 5. Validações já executadas

- `python -m pytest -q agent/tests` → **71 passed**.
- `python -m compileall -q agent` → OK.
- `docker compose up --build -d` → proxy e agent no ar; frontend HTTP 200.
- `docker compose exec agent python -c ".../health"` → `{"ok": true, "status": "ready"}`.
- `python agent/tests/manual_smoke.py` com `openrouter/free` → 6 cenários com cards, texto final e tools conferidos via `/admin/log`.
- Testes específicos de imagem: `user_content` filtra URLs inválidas/limita a 4, e o teste de cenário confirma que as imagens chegam ao roteador, à seletora e à resposta final.
- Smoke real via proxy com `data:image/jpeg;base64,...`: turno `outcome=done`, tools chamadas normalmente e a resposta final citou "Vi a referência que você enviou".
- Chamada real à OpenRouter com `ROUTER_TOOLS` (`openrouter/free`) retornou `tool_calls` interpretável: `recommend` com `queries`, `colors`, `max_price` e `types`.
- Testes de tempo: turno normal grava `outcome=done` + `timings` (rota, busca, try-on, resposta); `MAX_TURN_S=0,01` com LLM lento gera feedback `Tempo esgotado`, erro amigável e `outcome=timeout`.
- Log das tools passou a incluir `conversation_id`, `tool`, `status`, `attempt` e `duration_ms`; testes unitários verificam os caminhos de sucesso e erro/retry.
- Turno real via proxy (`timing-check-1`): agente gravou `outcome=done`, `duration_ms=848`, `timings={route_ms: 842, answer_ms: 0}` no SQLite e no log estruturado.
- Turno real via proxy (`timing-check-2`): log do container permite reconstruir a sequência `search_by_text → garment_creation ×2 → show_artifact ×2 → tryon → show_artifact`, cada linha com `conversation_id`, `status`, `attempt` e `duration_ms`, mais a linha final `outcome=error` por `429` da cota free.
- RF-07: 9 testes unitários cobrem gênero por campo/tags/descrição, perfil como fallback, unissex, tamanho por `sizes`/preferência, catálogo sem tamanho e a composição com preço/cor; os 6 cenários continuam passando.
- RF-07 com dados reais da tool (`search_by_text` "camisa"): `FEMALE` manteve 5 peças unissex e descartou `p28`/`p21` (masculinas); `MALE` manteve as 7. Nenhum produto do catálogo expõe tamanho, então esse filtro permaneceu inerte sem descartar nada.
- RF-14/E1–E3: `agent/tests/faults_e2e_check.py` roda proxy real + agente real com `agent/faults/e1-e3.json` e `FakeLLM`; os 3 casos terminam `done` com o número esperado de chamadas. No compose, `FAULTS_FILE=/faults/e1-e3.json` reproduziu os mesmos 3 desfechos via `/chat` e `/admin/log`.
- RF-14/`429`: `LLMClient.text()` passou a converter erros HTTP em `LLMError`; com a cota free esgotada, o compose sem faults voltou a terminar `outcome=done` com a resposta determinística.
- RF-15: `AgentRuntime.graph` expõe um `CompiledStateGraph` com os nós `route`, `search`, `tryon`, `review`, `small_talk`, `answer` e `finalize`. Os 6 cenários continuam passando com o mesmo contrato SSE; `test_graph.py` verifica a estrutura do grafo.
- RF-15: rebuild da imagem do agente com `langgraph==1.2.24` (51 passed, 1 skipped no Python 3.11) e smoke no compose com `FAULTS_FILE=/faults/e1-e3.json`: E1/E2/E3 terminaram `done` com feedback de etapa e número esperado de tentativas; proxy restaurado sem faults depois.
- RF-15/timeout: o `duration_ms` do turno abortado passou a ser no mínimo `MAX_TURN_S`, evitando leitura de 0 ms em Windows (resolução de ~15 ms do relógio).
- RF-15: grafo LangGraph versionado com os pipelines como nós; `.env` fora dos commits; PR #1 aberto.
- E7: `python -m pytest -q agent/tests/test_e7_clarify.py` → **10 passed**. O fallback offline, o roteador JSON e o `tool_call` nativo terminam com `intent=clarify`, pergunta com `?`, nenhuma tool e `outcome=done`. O teste de regressão garante que “me sugere algo pra um jantar” continue como `recommend`.
- E7 no compose recém-criado: `POST /chat` com “me ajuda” e `user_id=u_ana` → HTTP 200, texto “Pode me contar um pouco mais? Diga a ocasião, a cor ou a peça que você procura.”, nenhuma ferramenta em `/admin/log` e 1 turno registrado.
- Fora do domínio: `python -m pytest -q agent/tests/test_out_of_domain.py` → **9 passed**. O pedido “você consegue escrever um programa python que gere uma calculadora?” terminava em `recommend` com try-on; agora vira `small_talk` com resposta “Sou a Doris, assistente de moda. Não escrevo programas…”, zero tools e nenhum card. A correção atua no fallback heurístico e também corrige uma `tool_call` nativa/classificação JSON mal feita; “camisa com estampa de código de barras” continua como `recommend`.
- Fora do domínio no compose recriado: `POST /chat` com a pergunta exata e `user_id=u_ana` → HTTP 200, texto “Sou a Doris, assistente de moda. Não escrevo programas, mas posso te ajudar a encontrar peças, montar looks ou opinar sobre o seu look.”, nenhuma ferramenta em `/admin/log` e nenhum card/try-on. Container: `python -m pytest -q tests` → **70 passed, 1 skipped**.
- T5.2: `docker compose down -v && docker compose up --build -d` removeu `agent-data`, `proxy-data` e a rede, recriou volumes/imagens e o `/health` do proxy respondeu `{"ok": true}`. `python agent/tests/manual_smoke.py` terminou com exit 0 nos 9 turnos (6 cenários), sem eventos `error`; `/admin/log` mostrou 7 chamadas nos turnos de recomendação, 2 em `look_review` e 0 em `small_talk`.
- Container recriado do zero: `docker compose exec agent python -m pytest -q tests` → **61 passed, 1 skipped** (o E2E do proxy não roda dentro da imagem); `docker compose exec agent python -c ".../health"` → `{"ok": true, "status": "ready"}`.

---

## 6. O que falta, em ordem de prioridade

Nada pendente. Os dois itens que antes ocupavam esta seção foram concluídos e validados:

1. ~~**Smoke do zero (T5.2):** executar `docker compose down -v && docker compose up --build -d`, rodar os 6 cenários e conferir `/admin/log`.~~ Feito: volumes recriados, 6 cenários com exit 0 e `/admin/log` conferido.
2. ~~**Teste dedicado para E7:** validar variações vagas como “me ajuda” e garantir pergunta de esclarecimento.~~ Feito: `test_e7_clarify.py` com 10 testes, mais validação ponta a ponta pelo proxy.

### Evoluções opcionais (não bloqueantes)

- Avaliar um `checkpointer` do LangGraph caso seja necessário retomar turnos longos.
- Substituir `openrouter/free` por um modelo free fixo após comparar qualidade.
- Adicionar backoff explícito em `429` do plano free.
- Embeddings/sinônimos para a busca; tracing externo; CI no PR.

---

## 7. Fora de escopo / decisões registradas

- Criar peças a partir de fotos enviadas pela pessoa: a tool só aceita `search_item_id`.
- Try-on com múltiplas peças: a API responde `unsupported_combination`.
- Alterar `proxy/`, `seed-images/`, frontend ou testes do proxy.

---

## 8. Evidências versionadas

| Artefato | Local |
|---|---|
| Contrato e implementação | `agent/app.py`, `agent/sse.py`, `agent/models.py` |
| Orquestração | `agent/orchestrator.py` |
| Pipelines | `agent/pipelines/` |
| Persistência | `agent/conversation_store.py` |
| Clientes externos | `agent/tools_client.py`, `agent/llm_client.py` |
| Prompts | `agent/prompts/` |
| Testes e smoke | `agent/tests/` |
| Documentação de entrega | `agent/README.md` |
| Requisitos / plano / arquitetura / aceite | `spec/` |
| Compose | `docker-compose.yml` |
| Commits | ver `git log` na branch `solucao` |
| PR | [#1](https://github.com/JonathanRibeiro92/doris-agent-challenge/pull/1) |

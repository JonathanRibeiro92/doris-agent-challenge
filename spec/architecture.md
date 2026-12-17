# Arquitetura Proposta — Agente da Doris

## 1. Visão geral

```mermaid
flowchart LR
  subgraph Proxy["proxy (existente)"]
    CHAT[/chat SSE\]
    TOOLS[/tools/*\]
  end
  subgraph Agent["agent/ (nosso)"]
    API[app.py FastAPI]
    ORC[orchestrator.py]
    GR[graph.py LangGraph]
    Q[t1.2 ToolsClient httpx]
    L[t1.5 LLMClient OpenRouter]
    DB[(conversation_store.py SQLite)]
    PIP[pipelines/ search · tryon · look_review · smalltalk]
    SSE[sse.py]
  end
  CHAT -->|request OpenAI + metadata| API
  API --> ORC --> GR --> PIP
  PIP --> Q --> TOOLS
  PIP --> L --> OR["OpenRouter"]
  GR <--> DB
  API --> SSE --> CHAT --> UI[Frontend]
  TOOLS -. show_artifact .-> UI
```

**Decisão (atualizada na RF-15):** a máquina de estados é um `StateGraph` do LangGraph em `graph.py`. Os módulos de `pipelines/` continuam sendo as unidades de trabalho, agora expostas como nós; as arestas condicionais substituem o antigo `if/else` do `orchestrator.py`.

## 2. Máquina de estados do turno

```mermaid
stateDiagram-v2
  [*] --> Parse: app.py valida o request
  Parse --> Recall: orchestrator carrega histórico + preferências
  Recall --> Route: nó route (LangGraph)
  Route --> Search: recommend → nó search (pipelines/search.py)
  Route --> Looks: look_review → nó review
  Route --> Chat: small_talk/clarify → nó small_talk
  Search --> Tryon: há produtos → nó tryon (pipelines/tryon.py)
  Search --> Finalize: busca vazia (texto amigável)
  Tryon --> Answer: nó answer (stream final)
  Looks --> Finalize
  Chat --> Finalize
  Answer --> Finalize: nó finalize define outcome=done
  Finalize --> Persist: orchestrator salva turno + duração
  Persist --> [*]: finish_reason + [DONE]
```

## 3. Sequência do cenário 1 (fluxo feliz)

```mermaid
sequenceDiagram
  participant F as Frontend
  participant P as Proxy
  participant A as Agente
  participant O as OpenRouter
  participant T as Tools
  F->>P: /chat "camisa linho branca até R$300"
  P->>A: /v1/chat/completions (user, conversation_id, profile, mensagem)
  A-->>P: feedback "Buscando peças…" (running)
  A->>T: search_by_text("camisa de linho branca")
  T-->>A: p01 249,90 / p02 459,00 …
  A->>A: filtra preço <= 300, cor branca ⇒ p01
  A-->>P: feedback "Criando a peça…" (running)
  A->>T: garment_creation(p01)
  T-->>A: garment_id
  A-->>P: feedback "Gerando seu try-on…" (running)
  A->>T: tryon(garment_id)
  T-->>A: tryon_id, image_url
  A->>T: show_artifact(TRYON_CARD, tryon_id)
  A-->>P: feedback "Pronto" (done) + texto em chunks
  A-->>P: finish_reason=stop + [DONE]
  P-->>F: SSE com texto + feedback + artifact
```

## 4. Estrutura de arquivos sugerida

```
agent/
├── app.py                    # /health, /v1/chat/completions (T2.4)
├── config.py                 # PROXY_URL, OPENROUTER_API_KEY, modelos, timeouts (T1.1)
├── models.py                 # Pydantic: ChatRequest, ToolEnvelope, Intenção (T1.1)
├── sse.py                    # helpers de streaming (T1.3)
├── tools_client.py           # httpx assíncrono p/ 7 tools (T1.2)
├── llm_client.py             # OpenRouter chat + tool calling (T1.5)
├── tool_definitions.py       # schemas das funções do roteador (T1.5)
├── conversation_store.py     # SQLite: mensagens (T1.4)
├── preferences.py            # SQLite: preferências por user (T3.4)
├── orchestrator.py           # transporte SSE + estado inicial/final do turno (T2.1, T3.3)
├── graph.py                  # LangGraph: nós, arestas condicionais e stream custom (RF-15)
├── pipelines/
│   ├── __init__.py
│   ├── search.py             # busca, filtro, seleção (T2.2)
│   ├── tryon.py              # garment + tryon + show (T2.3)
│   ├── look_review.py        # opinião de look (T3.1)
│   └── smalltalk.py          # resposta direta (T3.2)
├── prompts/
│   ├── router_tools.md       # persona + regras para tool calling (T1.5, T4.1)
│   ├── router.md             # classificação de intenção via JSON (fallback, T2.1)
│   └── answer.md/search.md/review.md  # respostas e seleção
├── tests/
│   ├── test_sse.py / test_tools_client.py / test_store.py  (T1.6)
│   └── test_scenarios.py                                  (T4.4)
├── requirements.txt          # + httpx, langgraph==1.2.24, pytest
├── Dockerfile                # existente; ajustar se precisar de volume/entrypoint
└── README.md                 # entrega obrigatória (T5.1)
```

## 5. Modelo de dados

```mermaid
erDiagram
  TURN {
    string conversation_id PK
    string user_id
    int seq
    string role
    string content
    json  metadata
    datetime created_at
  }
  PREFERENCE {
    string user_id PK
    string key PK
    string value
    datetime updated_at
  }
  TURN ||--o{ PREFERENCE : "extraída de"
```

- **Chave de memória de longo prazo:** `user_id` completo (inclui `__sufixo`).
- **Chave de histórico:** `conversation_id` + sequência.
- **Estado volátil do turno** (resultados da busca atual, para resolver "a jaqueta"): dicionário em `orchestrator.py` persistido no store de conversa.

## 6. Decisões e trade-offs

| Decisão | Por quê | Trade-off |
|---|---|---|
| SQLite em arquivo com volume no compose | Simples, sem serviço extra, sobrevive a restart | Não escala horizontalmente — irrelevante aqui |
| Filtro determinístico em Python antes do LLM | Evita que o modelo "alucine" preço/cor | Menos flexível para pedidos ambíguos; compensar com prompt |
| Um LLM para rotear + outro para responder (mesmo modelo) | Custo/latência menores | Duas chamadas; usar `gemini-3.8-flash` no roteador se necessário |
| Tool calling nativo da OpenAI API via OpenRouter | Implementado em `LLMClient.call_tools()`; o roteador chama `recommend`/`look_review`/`small_talk`/`clarify` | Modelos sem suporte caem no roteador JSON e depois em regras; a execução das tools do proxy continua nos pipelines |
| `show_artifact` sempre antes do texto final | Garante que o card apareça no turno correto | Ordem de eventos precisa ser testada (o proxy drena artefatos no `done`) |
| LangGraph com os pipelines como nós (RF-15) | Fluxo explícito em `graph.py`, rastreável e extensível; o transporte SSE fica só no `orchestrator.py` | Mais uma dependência (`langgraph`) e necessidade de repassar eventos pelo canal `custom` |

## 7. Orçamento de tempo (turno de 100 s)

| Etapa | Pior caso |
|---|---|
| Roteador (LLM small) | ~3 s |
| Busca | 1 s |
| Seleção (LLM) | ~5 s |
| `garment_creation` (paralelo) | 5 s |
| `tryon` | 12 s |
| Resposta final (LLM streaming) | ~10 s |
| **Total estimado** | **~36 s** → folga para retrys e variações |

Regra: **nunca** encadear dois try-ons; usar `asyncio.gather` para criar várias peças; abortar com erro amigável antes de 90 s.

Implementado em `orchestrator.py`: `asyncio.timeout_at(started + MAX_TURN_S)` envolve o turno inteiro. O `meta` do turno e o log registram `outcome` (`done`/`timeout`/`error`), `duration_ms` e `timings` por etapa. Em paralelo, `tools_client.py` registra `tool`, `status`, `attempt` e `duration_ms` a cada chamada. O padrão de `MAX_TURN_S` é 92 s, abaixo do corte de 100 s do proxy.

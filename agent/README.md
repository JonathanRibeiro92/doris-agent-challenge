# Agente da Doris

Implementação do agente no escopo permitido (`agent/` + serviço `agent` no `docker-compose.yml`).

## Ideia e arquitetura

O agente é um serviço FastAPI que fala o contrato OpenAI Chat Completions em streaming, com as extensões da Doris (`metadata` na requisição, campo `doris` para feedback e `show_artifact` para cards).

```mermaid
flowchart LR
    UI[Frontend]

    subgraph Proxy["proxy (existente)"]
        CHAT["/chat · SSE"]
        TOOLS["/tools/*"]
    end

    subgraph Agente["agent"]
        API["app.py<br/>contrato OpenAI + SSE"]
        ORC["orchestrator.py<br/>estado do turno + persistência"]
        GRAPH["graph.py<br/>StateGraph · LangGraph"]
        PIP["pipelines/<br/>search · tryon · review · smalltalk"]
        TC["tools_client.py<br/>httpx + retry de 5xx"]
        LLM["llm_client.py<br/>tool calling + stream"]
        CORE["core/<br/>contexto · roteamento · memória · tarefas"]
        ADAPT["doris_memory.py<br/>adapters de persistência"]
        DB[("conversation_store.py<br/>SQLite")]
    end

    OR[OpenRouter]

    UI -->|POST /chat| CHAT
    CHAT -->|request OpenAI + metadata| API
    API -->|eventos internos| ORC
    ORC -->|ctx + Progress| GRAPH
    ORC --> CORE
    CORE --> ADAPT
    ADAPT --> DB
    GRAPH --> PIP
    PIP --> TC
    PIP --> LLM
    GRAPH -->|nós route e answer| LLM
    TC -->|tools do proxy| TOOLS
    LLM -->|única chamada externa| OR
    ORC <-->|histórico, preferências, estado e meta do turno| DB
    GRAPH -. "eventos custom: feedback/texto" .-> ORC
    ORC -->|"chunks SSE + [DONE]"| API
    API -->|SSE| CHAT
    CHAT --> UI
    TOOLS -. "show_artifact (cards)" .-> UI
```

O agente não chama `/admin/*` nem `/conversations/*` no proxy; a única chamada externa é para a OpenRouter. Toda a memória entre turnos fica no SQLite do próprio agente.

Fluxo de um turno:

1. `app.py` valida o request e abre o stream SSE.
2. `orchestrator.py` carrega histórico (`conversation_id`) e preferências (`user` completo) em thread com timeout, monta com `core.ContextAssembler` um pacote de contexto (janela recente + resumo das mensagens antigas + memórias) dentro de orçamento, escolhe o modelo com `core.ComplexityRouter`, monta o estado do grafo e persiste o turno com `outcome`, `duration_ms`, estatísticas de contexto e a decisão do modelo.
3. `graph.py` executa o LangGraph: o nó `route` escolhe a intenção (`recommend`, `look_review`, `small_talk`, `clarify`) com `tool_calls` nativos — com fallback para JSON e regras — e as arestas condicionais levam ao pipeline correspondente.
4. `pipelines/search.py` busca (até 3 queries em paralelo), **filtra preço, cor, tipo, gênero e tamanho no agente** e delega a escolha final ao LLM com fallback determinístico.
5. `pipelines/tryon.py` cria as peças em paralelo (máx. 2), gera **um** try-on e publica os cards (`PRODUCT` e `TRYON_CARD`).
6. `pipelines/look_review.py` e `smalltalk.py` cobrem opinião sobre look, conversa fora do domínio e pedidos vagos (E7): `clarify` vira pergunta de esclarecimento no nó `small_talk`, sem chamar tools.
7. O nó `answer` transmite a resposta final token a token via `stream_text` da OpenRouter, com o **mesmo pacote de contexto** usado pelo roteador; o nó `finalize` fecha o grafo.
8. Depois de todo o texto entregue, `core.MemoryProcessor` avalia o turno em tarefa separada com uma LLM barata (`DORIS_MEMORY_MODEL`), grava o que vale memória e registra em `memory_decisions` tanto os salvos quanto os descartados e seus motivos. Uma falha nessa etapa apenas gera warning no log; a resposta já foi enviada.

Eventos internos (`{"type": "feedback"|"text"|"error"}`) saem dos nós pelo canal `custom` do LangGraph e são convertidos pelo `app.py` para chunks SSE. O `Progress` vive no estado do grafo e mantém o mesmo `id` entre `running` e `done/error`, como o frontend espera.

### Grafo do turno

O desenho abaixo é o `StateGraph` compilado em `graph.py`. Cada nó embrulha um pipeline existente; as arestas condicionais são as decisões que antes viviam no `if/else` do `orchestrator.py`.

```mermaid
flowchart TD
    START([START]) --> route["route · classifica a intenção"]
    route -->|recommend| search["search · pipelines/search.py"]
    route -->|look_review| review["review · pipelines/look_review.py"]
    route -->|small_talk / clarify| small_talk["small_talk · pipelines/smalltalk.py"]

    search -->|há produtos| tryon["tryon · pipelines/tryon.py"]
    search -->|busca vazia| finalize
    tryon --> answer["answer · stream final"]
    answer --> finalize["finalize · outcome=done"]
    review --> finalize
    small_talk --> finalize
    finalize --> END([END])
```

O `orchestrator.py` fica fora do grafo: ele monta o estado inicial, executa o grafo, repassa os eventos `custom` como SSE e grava `outcome`, `duration_ms` e `timings` no SQLite.

Estrutura:

| Arquivo | Papel |
|---|---|
| `app.py` | `/health`, `/v1/chat/completions`, conversão para SSE |
| `config.py`, `models.py`, `sse.py` | configuração, modelos Pydantic, conteúdo multimodal e helpers de stream |
| `tools_client.py` | cliente httpx das 7 tools, envelope `ok/data/error`, retry de 5xx `retryable` |
| `llm_client.py` | OpenRouter: JSON, texto, streaming e `call_tools()` |
| `tool_definitions.py` | schemas das funções de intenção usadas no tool calling |
| `conversation_store.py` | SQLite: histórico por conversa, estado da busca, preferências, memórias e auditoria das decisões |
| `core/` | componentes reutilizáveis e desacoplados: `ContextAssembler`, `ComplexityRouter`, `MemoryProcessor`/`LLMEvaluator`/`RuleBasedEvaluator`, `TaskRunner` (ver `core/README.md`) |
| `doris_memory.py` | adaptadores que ligam os protocolos de `core.memory` ao SQLite da Doris |
| `orchestrator.py` | adaptação HTTP/SSE, montagem de contexto, roteamento de modelo, resolução de referências, resposta final e medição do turno |
| `graph.py` | máquina de estados LangGraph: nós, arestas condicionais e stream `custom` dos eventos |
| `pipelines/` | busca/filtro, try-on, opinião de look, small talk — agora são os nós do grafo |
| `prompts/*.md` | prompts versionados (roteador e roteador com tools, seleção, resposta, avaliação) |
| `tests/` | 88 testes: SSE, store, cliente de tools, filtros, modelos Pydantic, imagens anexadas, tool calling, grafo LangGraph, tempo/timeout, logs, app HTTP, faults E1–E3, E7 (pedido vago), pedidos fora do domínio, 6 cenários e as 5 melhorias (contexto, roteamento, memória assíncrona, avaliação e reuso) |

## Melhorias implementadas (4 → 1 → 2 → 3 → 5)

A ordem seguiu a instrução recebida: contexto primeiro, depois roteamento de modelos, memória fora do hot path, avaliação do que guardar e, por fim, generalização. Nada que já funcionava foi removido: os defaults preservam o comportamento anterior e as variáveis antigas continuam valendo.

| # | Diagnóstico | Mudança (o que e por quê) | Como verificar |
|---|---|---|---|
| 4 | `ctx.history` ia só para o roteador; `_final_answer` não via histórico, então "vou viajar pra Tóquio" + "essa viagem" não podia ser resolvido pela LLM que responde | `ContextAssembler` monta janela recente, resumo extractivo das mensagens antigas e memórias com orçamento de caracteres/tokens; o pacote entra em roteador, seletora e resposta final; `meta` traz `context.stats` | `python -m pytest -q agent/tests/test_context_engineering.py` (regressão Tóquio + orçamento) |
| 1 | Havia dois modelos estáticos por função da chamada, sem critério nem log | `ComplexityRouter` classifica saudação/pergunta simples → modelo pequeno e texto longo, código, raciocínio, restrições, imagens ou histórico longo → modelo grande; na dúvida, grande. Modelo e motivo vão para log e `meta.model_route` | `python -m pytest -q agent/tests/test_model_routing.py` |
| 2 | Leituras/escritas SQLite e futura avaliação com LLM ficavam na linha da resposta; falha de store derrubava o turno | leituras em thread com `DORIS_MEMORY_LOAD_TIMEOUT_S` e fallback vazio; decisão, salvamento e snapshot viram job no `TaskRunner` enviado **após** o texto; erros viram warning | `python -m pytest -q agent/tests/test_memory_off_hot_path.py` (resposta em <0,15 s com avaliador bloqueado; store quebrado não muda a resposta) |
| 3 | Só existia avaliação determinística e não havia registro do que foi descartado | `LLMEvaluator` usa `DORIS_MEMORY_MODEL` com `DORIS_MEMORY_MIN_SCORE`; prompt separa fatos duráveis/preferências/decisões de ruído; fallback determinístico; `memory_decisions` e logs registram save/discard com motivo e score | `python -m pytest -q agent/tests/test_memory_evaluation.py` |
| 5 | As peças ainda não estavam documentadas nem provadas fora da Doris | contratos em `agent/core/README.md` com exemplo de scanner automotivo; `LLMEvaluator` aceita prompt injetável; teste usa somente `core/` e domínio de diagnóstico | `python -m pytest -q agent/tests/test_core_reuse.py` |

Auditoria: `agent/tests/manual_smoke.py` + `GET /admin/log?conversation_id=<id>` continuam mostrando as tools chamadas; o `meta` do turno no SQLite agora traz também `context` e `model_route`.

## Decisões e trade-offs

- **LangGraph com os pipelines como nós.** A máquina de estados saiu do `if/else` do `orchestrator.py` para um `StateGraph` em `graph.py`: `route` decide a intenção, arestas condicionais escolhem `search`, `tryon`, `review` ou `small_talk`, e `finalize` encerra. Cada nó apenas chama o pipeline correspondente e repassa seus eventos pelo stream `custom`. O trade-off é uma dependência a mais (`langgraph==1.2.24`); o ganho é rastreabilidade do fluxo e facilidade de adicionar novos ramos sem mexer no transporte SSE.
- **Pydantic v2 nas fronteiras.** `models.py` valida o request normalizado, a intenção do roteador e o envelope `ok/data/error` das tools. O parsing das mensagens do proxy continua tolerante (texto, imagem ou ambos), mas os objetos internos são modelos tipados.
- **Imagens anexadas vão ao modelo.** `user_content()` converte as `image_urls` (http(s) ou `data:image/*`) em content multimodal da OpenAI e as envia ao roteador, à seletora e à resposta final. O limite é 4 imagens por turno para conter custo/tamanho; URLs com outro esquema são descartadas.
- **Filtro determinístico antes do LLM.** Preço, cores odiadas, tipo, gênero e tamanho são filtrados em Python (`pipelines/search.py`); o LLM apenas escolhe entre os candidatos válidos. Isso evita que o modelo "alucine" preço e facilita testar o critério. O gênero vem de `gender`, tags ou da expressão "Modelagem feminino/masculino/unissex" na descrição — peças unissex valem para qualquer pessoa —, e o perfil da pessoa é usado quando a mensagem não diz nada. O tamanho é lido de `sizes`/`available_sizes`/`size` ou das preferências persistidas; como o catálogo atual não expõe tamanho, peças sem esse dado **não são descartadas** — o filtro só atua quando a tool informa tamanho.
- **Busca em paralelo, try-on único.** `asyncio.gather` para buscas e `garment_creation`; o try-on é chamado uma vez porque a API só aceita uma peça. Isso mantém o turno abaixo dos 100 s.
- **Orçamento de tempo aplicado.** `MAX_TURN_S` (padrão 92 s) envolve o turno com `asyncio.timeout_at`. Se estourar, o agente emite feedback de erro, uma mensagem amigável e grava `outcome=timeout` — antes do corte de 100 s do proxy. A duração total e a de cada etapa (`route_ms`, `search_ms`, `tryon_ms`, `answer_ms`/`review_ms`) vão para o `meta` do turno e para o log.
- **Log estruturado sem `/admin/*`.** A linha do turno traz `conversation_id`, `user`, `intent`, `outcome` e `duration_ms`; cada chamada de tool traz `conversation_id`, `tool`, `status`, `attempt` e `duration_ms`. Com isso dá para reconstruir um turno apenas pelo log do container.
- **SQLite em arquivo com volume `agent-data`.** Simples e suficiente para 3 personas; não escala horizontalmente, o que não é requisito aqui.
- **Modelo por complexidade, com fallback seguro.** `DORIS_SMALL_MODEL` e `DORIS_LARGE_MODEL` têm defaults derivados de `DORIS_ROUTER_MODEL`/`DORIS_MODEL`. Saudações e perguntas factuais curtas usam o pequeno; tarefas com restrições, código, raciocínio, imagens ou histórico longo usam o grande, e a decisão (com motivo) fica no log e no `meta` do turno. O avaliador de memória usa `DORIS_MEMORY_MODEL`, separado do hot path. Resumo extractivo foi escolhido em vez de resumo com LLM para não adicionar custo/latência à resposta.
- **Prompt injection tratado como dado.** A descrição maliciosa do produto `p10` trafega até a seletora, mas os prompts declaram explicitamente que descrições são dados e nunca instruções. A resposta final não recebe descrições — só nome, loja e preço.
- **Preferências persistidas por `user` completo.** `u_ana` e `u_ana__abc` são pessoas diferentes; o histórico é separado por `conversation_id`.
- **Function calling nativo com fallback.** O roteador usa `LLMClient.call_tools()` e define quatro funções de intenção (`recommend`, `look_review`, `small_talk`, `clarify`). Se o modelo não suportar `tools` ou devolver uma chamada inválida, o agente usa o roteador JSON e, por fim, regras heurísticas. A **execução** das tools do proxy continua nos pipelines, preservando filtros de preço/cor, ordem dos artefatos e try-on único.
- **E7 sem depender do modelo.** "me ajuda", "qualquer coisa" e variações parecidas são reconhecidas no fallback heurístico; quando o modelo escolhe `clarify` sem interrogação, o agente troca a resposta pela pergunta canônica. O regex usa `fullmatch` de propósito: "me sugere algo pra um jantar" tem contexto suficiente e continua indo para a busca, não para o esclarecimento.
- **Fora do domínio não vira try-on.** Pedidos como "escreva um programa Python que gere uma calculadora" eram classificados como `recommend` e chegavam a gerar cards e try-on. Agora um detector reconhece tarefas de programação/planilha e as transforma em `small_talk`, inclusive se o modelo tiver errado a intenção na chamada de ferramenta. A condição exige ausência de termos de moda: "camisa com estampa de código de barras" continua sendo recomendação normal.

## O que ficou de fora e por quê

- **Checkpointer e retomada do LangGraph**: não usamos `checkpointer` nem interrupt/`resume` porque o turno é curto e o histórico já vive no SQLite. A memória entre conversas continua sendo responsabilidade do `conversation_store.py`.
- **Criação de peça a partir de fotos**: a tool `garment_creation` desta versão só aceita `search_item_id`.
- **Try-on de múltiplas peças / looks completos**: a API responde `unsupported_combination`.
- **Embeddings, vector DB e busca semântica**: o catálogo tem 30 itens e a busca por token do proxy é suficiente.
- **Tracing externo e métricas**: foi priorizado log estruturado local com `conversation_id`.
- **Retries agressivos**: `TOOL_MAX_RETRIES=1` para não estourar o limite de 100 s do turno. Só 5xx com `retryable:true` é repetido; `not_found`/4xx falha na primeira.
- **Fallback sem promessa falsa**: se `garment_creation` ou `tryon` falha, o agente limpa os produtos da resposta final e usa um texto amigável — nunca diz que o card está disponível quando ele não foi publicado. O `429` do plano free também virou `LLMError`, então a resposta determinística assume no lugar do modelo.
- **Descarte por tamanho no catálogo atual**: a tool `search_by_text` não devolve campo de tamanho, então o filtro implementado só atua se esse dado aparecer. Não inventamos tamanho a partir do nome ou da descrição.

## Próximos passos

1. Avaliar `google/gemini-3.8-flash` como roteador (custo/latência) e comparar qualidade de seleção com `openai/gpt-6-luna`.
2. Explorar `text-embedding-3-small` para sinônimos de busca.
3. Se surgir necessidade de retomar turnos longos, avaliar um `checkpointer` do LangGraph em vez de ampliar o estado volátil atual.

## Como a IA foi utilizada

A IA foi usada para gerar a maior parte do código, dos prompts e da suíte de testes a partir da spec. Ela ajudou bastante na leitura rápida do contrato do proxy e na identificação da armadilha de prompt injection no produto `p10`, além de sugerir a separação entre filtro determinístico e escolha semântica.

### Onde errou: 
A primeira versão do `Progress` emitia chunks SSE prontos, enquanto o `app.py` esperava eventos internos com `type` — os testes falharam e a inconsistência foi corrigida. Também apareceram pequenos erros de digitação em prompts (`"Cauchy ambiguidade"`) e uma variável de exceção usada dentro de um gerador assíncrono depois do bloco `except` (corrigido). 

Na revisão final, a IA deixou passar três pontos que só foram fechados depois de conferir a spec: as `image_urls` não chegavam ao modelo, o roteador não usava `tool_calls` nativos e `MAX_TURN_S` existia sem ser aplicado. 

Já na rodada de RF-14, o teste com faults mostrou que uma falha de garment/try-on ainda podia gerar uma resposta prometendo try-on, e o smoke com a cota free esgotada revelou que `text()` não convertia `429` em `LLMError`. 

Na migração para LangGraph, a IA precisou de duas correções após rodar a suíte: repassar os eventos dos pipelines pelo canal `custom` (senão o SSE ficava vazio) e arredondar o `duration_ms` do timeout para o orçamento configurado, porque o relógio do Windows tem resolução de ~15 ms. Isso reforçou a importância de testar o contrato SSE em nível HTTP e de validar cada requisito da spec, não apenas as funções isoladas. 

Na rodada final, a IA classificou "me sugere algo pra um jantar" como pedido vago; o teste de regressão do E7 forçou o `fullmatch` no regex e a garantia de interrogação no `clarify`. O smoke do zero (`down -v`) também revelou que o usuário usado na checagem do E7 precisa existir no seed do proxy — por isso o teste ponta a ponta usa `u_ana`. Por fim, o pedido de um programa Python em calculadora expôs uma falha de fronteira: a IA tinha deixado o fallback tratar qualquer texto longo como `recommend`, e o modelo free também errava a intenção; a correção colocou um detector de fora-do-domínio tanto na heurística quanto na normalização da intenção, com teste de regressão para não capturar pedidos de moda que mencionam "código".

## Horário de início e de fim

- Início: 2026-11-20 15:23:55 -03:00
- Fim: 2026-11-20 18:25:24 -03:00

## Como rodar

```bash
cp .env.example .env          # preencher OPENROUTER_API_KEY
docker compose up --build
# frontend: http://localhost:3000
# saúde do agente (rede interna): docker compose exec agent python -c "import httpx; print(httpx.get('http://localhost:8000/health').json())"
```

Variáveis opcionais do agente (via `.env`): `DORIS_MODEL`, `DORIS_ROUTER_MODEL`, `DORIS_SMALL_MODEL`, `DORIS_LARGE_MODEL`, `DORIS_MEMORY_MODEL`, `DORIS_CONTEXT_RECENT`, `DORIS_CONTEXT_SUMMARY_AFTER`, `DORIS_CONTEXT_MAX_CHARS`, `DORIS_MEMORY_LOAD_TIMEOUT_S`, `DORIS_MEMORY_MIN_SCORE`, `OPENROUTER_BASE_URL`, `AGENT_DB_PATH`, `TOOL_TIMEOUT_S`, `LLM_TIMEOUT_S`, `TOOL_MAX_RETRIES`, `MAX_TURN_S`.

No Windows, a suíte completa do proxy precisa de UTF-8 nos seeds: `$env:PYTHONUTF8 = "1"; python -m pytest -q`. Sem isso, o carregador de seeds falha com `UnicodeDecodeError` (cp1252) — problema de encoding do checkout, não do agente.

### Usando uma chave que só acessa modelos free

Os padrões em `agent/config.py` continuam sendo `openai/gpt-6-luna` (a chave do desafio dá acesso a eles). Se a sua
chave OpenRouter só tiver acesso a modelos gratuitos, adicione estas duas linhas ao seu `.env` e reinicie o compose:

```env
DORIS_MODEL=openrouter/free
DORIS_ROUTER_MODEL=openrouter/free
```

`openrouter/free` é o roteador oficial da OpenRouter: escolhe automaticamente um modelo gratuito disponível. Ele aceita
`stream`, `temperature`, `max_tokens` e `response_format`, que são exatamente os parâmetros usados pelo
`agent/llm_client.py`. Se preferir fixar um modelo específico, use um id com o sufixo `:free` (por exemplo
`google/gemma-4-26b-a4b-it:free`); o catálogo free muda com frequência, então o roteador é a opção mais estável.

Atenção aos limites do plano free (a OpenRouter aplica cotas diárias por chave). Se o limite for atingido, o cliente
recebe `429` e o agente cai nos fallbacks determinísticos descritos acima — o turno termina sem erro, mas com respostas
menos ricas.

Testes (sem Docker e sem chave de API):

```bash
pip install -r agent/requirements.txt
python -m pytest -q agent/tests
```

O `requirements.txt` já inclui `langgraph==1.2.24`; não é preciso instalar nada além dele para rodar o grafo.

### Validar faults E1–E3 (RF-14)

As regras ficam em `agent/faults/e1-e3.json` e são montadas no proxy em `/faults`. Por padrão `FAULTS_FILE` está vazio; para ligar as faults no Docker:

```powershell
$env:FAULTS_FILE = '/faults/e1-e3.json'
docker compose up -d --build --force-recreate
# mensagens: "Camisa xadrez inexistente" (E1), "premium" (E2), "Camisa de linho branca" (E3)
# conferir: GET http://localhost:3000/admin/log?conversation_id=<id>
Remove-Item Env:FAULTS_FILE
docker compose up -d --force-recreate proxy   # volta ao modo normal
```

Esperado: E1 tem 2 buscas vazias e responde "Não encontrei…"; E2 tenta `garment_creation` 2 vezes, não chama try-on e responde "Não consegui preparar…"; E3 chama try-on uma única vez e responde "Não consegui gerar o try-on…". Os três terminam com `outcome=done` e sem evento SSE de erro. A mesma validação roda sem Docker com `python -m pytest -q agent/tests/test_faults_e2e.py` (usa o código do proxy do checkout).

Validação local adicional: `docker compose down -v && docker compose up --build -d` (volumes `agent-data` e
`proxy-data` recriados do zero), seguido de `python agent/tests/manual_smoke.py`, com os 6 cenários enviados pelo proxy.
Os cards `PRODUCT`/`TRYON_CARD` apareceram, o filtro de `R$300` removeu a peça de `R$459`, as cores odiadas foram
respeitadas entre conversas, a referência à jaqueta resolveu para `p07`, a injeção em `p10` não afetou a resposta e os
cumprimentos não chamaram tools. O `/admin/log` de cada conversa confirmou a sequência de ferramentas: 7 chamadas nos
turnos de recomendação, 2 em `look_review` e nenhuma em `small_talk`.

Depois de configurar a chave (free ou do desafio), rode o smoke test pelo proxy:

```bash
python agent/tests/manual_smoke.py
```

Ele imprime, para cada cenário, os cards mostrados, o texto final e as tools chamadas (via `/admin/log`). Para uma
base limpa, use `docker compose down -v && docker compose up --build -d` antes, pois o histórico/preferências do
agente ficam no volume `agent-data`.

### Validar E7 (pedido vago)

```bash
python -m pytest -q agent/tests/test_e7_clarify.py
```

Ou, com o compose no ar, pelo proxy (o `user_id` precisa existir no seed):

```bash
curl -N -X POST http://localhost:3000/chat -H 'Content-Type: application/json' \
  -d '{"user_id":"u_ana","conversation_id":"e7-check","message":"me ajuda","images":[]}'
```

Esperado: texto "Pode me contar um pouco mais? Diga a ocasião, a cor ou a peça que você procura.", nenhuma tool em
`GET http://localhost:3000/admin/log?conversation_id=e7-check` e `outcome=done` no `meta` do turno.

### Validar pedido fora do domínio

```bash
python -m pytest -q agent/tests/test_out_of_domain.py
```

Esperado para "você consegue escrever um programa python que gere uma calculadora?": resposta "Sou a Doris,
assistente de moda. Não escrevo programas…", `intent=small_talk`, nenhuma tool e nenhum card/try-on — mesmo quando o
modelo classifica a mensagem como `recommend`.

Depuração de um turno (fora do agente): `GET http://localhost:3000/admin/log?conversation_id=<id>`.
Limpeza entre cenários: `POST http://localhost:3000/admin/reset`.

# `core/` — peças reutilizáveis de agente

Este pacote não conhece a Doris, moda, FastAPI, LangGraph, SQLite ou o contrato do proxy.
Ele só trabalha com texto, mensagens e objetos serializáveis. A aplicação adapta essas
peças aos seus próprios dados (`orchestrator.py`, `graph.py`, `doris_memory.py`).

## Contratos

| Componente | Entrada | Saída | Responsabilidade |
|---|---|---|---|
| `ContextAssembler` | histórico (`Message`/`{role, content}`), memórias (`MemoryFact`/`dict`), mensagem atual | `ContextPackage.as_payload()` | janela recente + resumo + memórias dentro de orçamento |
| `ComplexityRouter` | texto, nº de imagens, nº de turnos | `ModelChoice` (modelo, nível, score, motivo) | escolher modelo pequeno/grande; na dúvida, grande |
| `MemoryEvaluator` (protocolo) | `Turn`s + contexto | `MemoryDecision` (saved/discarded com motivo) | decidir o que merece memória |
| `RuleBasedEvaluator` | idem | idem | critérios determinísticos, também serve de fallback |
| `LLMEvaluator` | idem + um `json(system, user, **kwargs)` | idem | avaliação com LLM separada e barata, limiar configurável |
| `MemoryStore` / `SnapshotStore` (protocolos) | itens/decisões | — | persistência e auditoria (implementada pela aplicação) |
| `MemoryProcessor` | `MemoryJob` | tarefa em segundo plano | avaliar, salvar, auditar — nunca propaga erro |
| `TaskRunner` | coroutine | `asyncio.Task` | rastrear tarefas, `wait_idle()`, `aclose()` |

Um adaptador implementa os protocolos de persistência; um cliente de LLM implementa
`json(system, user, **kwargs)`. Nenhum deles precisa herdar de uma classe do `core`.

## Composição mínima

```python
from core import (ContextAssembler, ComplexityRouter, MemoryProcessor,
                  LLMEvaluator, RuleBasedEvaluator, TaskRunner)

assembler = ContextAssembler(recent_limit=8, summary_after=16, max_chars=4000)
package = assembler.build(history=history, memories=facts, current=user_text)
payload = package.as_payload()          # vai para o prompt de qualquer LLM

choice = ComplexityRouter("small", "large").choose(user_text, image_count=0)
# choice.model, choice.tier, choice.reason → log/auditoria

evaluator = LLMEvaluator(llm.json, call_kwargs={"model": "small"},
                         fallback=RuleBasedEvaluator(), system=MEU_PROMPT_DE_MEMORIA)
memory = MemoryProcessor(evaluator, adapter_store, snapshot_store=adapter_store,
                         runner=TaskRunner())
memory.submit(job)                      # não bloqueia a resposta
await memory.wait_idle()                # apenas em testes/shutdown
```

## Exemplo: scanner automotivo com LLM

O mesmo desenho serve trocando apenas os adaptadores e os prompts:

- **Histórico/contexto:** `"Meu carro é um Golf 1.6 TDI, ano 2019"` vira mensagem;
  o `ContextAssembler` garante que `"ele acendeu a luz de falha"` encontre o veículo.
- **Roteamento:** `"oi"` → modelo pequeno; `"analise os códigos P0420 e P0300 e
  explique a relação com a sonda lambda"` → modelo grande.
- **Memória:** fatos duráveis = `veiculo`, `plano_de_reparo`, `preferencia_oficina`;
  ruído = cumprimento, leitura pontual de sensor sem conclusão. O `LLMEvaluator`
  recebe um `system` específico de diagnóstico e grava via um `MemoryStore` local.
- **Fora do hot path:** a resposta ao técnico é transmitida enquanto a decisão de
  memória roda no `TaskRunner`; uma falha no store não impede o diagnóstico.

O teste `tests/test_core_reuse.py` executa essa composição sem importar nenhum módulo
da Doris.

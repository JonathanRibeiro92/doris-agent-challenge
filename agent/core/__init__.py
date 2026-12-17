"""Componentes reutilizáveis de agentes com LLM.

Nada aqui conhece Doris, moda, FastAPI ou o contrato do proxy: as peças recebem
mensagens, memórias e texto e devolvem objetos serializáveis. A camada específica
da aplicação (orchestrator/graph/pipelines) apenas adapta esses tipos.
"""
from __future__ import annotations

from .context import ContextAssembler, ContextPackage, MemoryFact, Message
from .memory import (LLMEvaluator, MemoryCandidate, MemoryDecision, MemoryEvaluator,
                     MemoryJob, MemoryProcessor, MemoryStore, RuleBasedEvaluator, Turn)
from .model_routing import ComplexityRouter, ModelChoice
from .tasks import TaskRunner

__all__ = [
    "ContextAssembler", "ContextPackage", "MemoryFact", "Message",
    "ComplexityRouter", "ModelChoice",
    "Turn", "MemoryCandidate", "MemoryDecision", "MemoryJob", "MemoryEvaluator",
    "MemoryStore", "MemoryProcessor", "RuleBasedEvaluator", "LLMEvaluator", "TaskRunner",
]

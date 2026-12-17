"""Executa a validação E1–E3 em um processo isolado (evita colisão dos módulos `app`)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CHECK = REPO / "agent" / "tests" / "faults_e2e_check.py"

# O container do agente não copia `proxy/`; a checagem roda no checkout local/CI.
pytestmark = pytest.mark.skipif(
    not (REPO / "proxy" / "app" / "main.py").is_file(),
    reason="validação exige o código do proxy no mesmo checkout",
)


def test_e1_e3_faults_end_to_end():
    env = os.environ.copy()
    # No Windows os seeds do proxy são UTF-8; o modo UTF-8 evita cp1252.
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([
        str(REPO / "agent"), str(REPO / "agent" / "tests"), str(REPO / "proxy"),
    ])
    result = subprocess.run(
        [sys.executable, str(CHECK)], cwd=REPO, env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stdout + result.stderr

    summary_line = next(line for line in result.stdout.splitlines()
                        if line.startswith("SUMMARY "))
    summary = json.loads(summary_line.removeprefix("SUMMARY "))
    assert summary["E1"]["buscas_vazias"] == 2
    assert "Não encontrei" in summary["E1"]["texto"]
    assert summary["E2"]["tentativas_garment"] == 2
    assert "Não consegui preparar" in summary["E2"]["texto"]
    assert summary["E3"]["tentativas_tryon"] == 1
    assert "Não consegui gerar o try-on" in summary["E3"]["texto"]

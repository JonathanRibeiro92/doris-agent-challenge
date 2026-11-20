import json

from sse import DONE, Progress, error_event, feedback_event, finish_event, frame, text_event


def _obj(sse: str) -> dict:
    assert sse.startswith("data: ") and sse.endswith("\n\n")
    return json.loads(sse[6:-2])


def test_text_chunk():
    obj = _obj(frame(text_event("Olá, ")))
    assert obj["choices"][0]["delta"]["content"] == "Olá, "
    assert obj["choices"][0]["finish_reason"] is None


def test_finish_and_error():
    assert _obj(frame(finish_event()))["choices"][0]["finish_reason"] == "stop"
    assert _obj(frame(error_event("boom")))["error"]["type"] == "agent_error"
    assert DONE == "data: [DONE]\n\n"


def test_feedback_field():
    obj = _obj(frame(feedback_event("tryon-1", "Gerando…", "running")))
    assert obj["choices"] == []
    assert obj["doris"] == {"type": "feedback", "id": "tryon-1",
                            "text": "Gerando…", "state": "running"}


def test_progress_keeps_stable_id():
    progress = Progress()
    running = progress.start("tryon", "Gerando…")
    done = progress.update("tryon", "Pronto")
    assert running == {"type": "feedback", "id": "tryon-1", "text": "Gerando…", "state": "running"}
    assert done["id"] == running["id"]
    assert done["state"] == "done"
    assert _obj(frame(feedback_event(done["id"], done["text"], done["state"])))["doris"]["id"] == "tryon-1"

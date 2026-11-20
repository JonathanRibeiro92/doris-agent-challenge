import pytest
from pydantic import ValidationError

from models import ChatRequest, RouteResult, ToolEnvelope, parse_request


def test_parse_request_extracts_contract_fields():
    body = {
        "model": "doris-agent",
        "stream": True,
        "user": "u_ana",
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "  Me acha uma camisa  "},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,abc"}},
        ]}],
        "metadata": {
            "conversation_id": "c1",
            "profile": {"name": "Ana", "gender": "FEMALE"},
        },
    }

    parsed = parse_request(body)

    assert isinstance(parsed, ChatRequest)
    assert parsed.user == "u_ana"
    assert parsed.conversation_id == "c1"
    assert parsed.profile["gender"] == "FEMALE"
    assert parsed.message.text == "Me acha uma camisa"
    assert parsed.message.image_urls == ["data:image/jpeg;base64,abc"]


def test_parse_request_rejects_missing_identity():
    with pytest.raises(ValueError):
        parse_request({"messages": [{"role": "user", "content": "oi"}], "metadata": {}})


def test_chat_request_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({
            "user": "u_ana", "conversation_id": "c1",
            "message": {"text": "oi"}, "campo_inexistente": 1,
        })


def test_chat_request_is_frozen_like_the_old_dataclass():
    parsed = ChatRequest(user="u_ana", conversation_id="c1", message={"text": "oi"})
    with pytest.raises(ValidationError):
        parsed.user = "u_bruno"


def test_route_result_validates_intent():
    with pytest.raises(ValidationError):
        RouteResult(intent="intencao_desconhecida")


def test_tool_envelope_validates_nested_error_and_ignores_extras():
    envelope = ToolEnvelope.model_validate({
        "ok": False,
        "error": {"code": "upstream_timeout", "message": "lento",
                  "retryable": True, "detalhe": "extra"},
        "meta": {"trace": "abc"},
    })

    assert envelope.ok is False
    assert envelope.error is not None
    assert envelope.error.code == "upstream_timeout"
    assert envelope.error.retryable is True

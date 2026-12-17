from conversation_store import ConversationStore


def test_history_is_per_conversation(tmp_path):
    store = ConversationStore(str(tmp_path / "a.db"))
    store.append_turn("c1", "u_ana", "user", "oi")
    store.append_turn("c1", "u_ana", "assistant", "olá")
    store.append_turn("c2", "u_bruno", "user", "outro")
    assert [t["content"] for t in store.recent("c1")] == ["oi", "olá"]
    assert [t["content"] for t in store.recent("c2")] == ["outro"]


def test_preferences_are_per_full_user_and_merge(tmp_path):
    store = ConversationStore(str(tmp_path / "b.db"))
    store.save_preferences("u_ana", {"disliked_colors": ["amarelo"], "size": "M"})
    store.save_preferences("u_ana__abc", {"style": "esportivo"})
    store.save_preferences("u_ana", {"style": "minimalista", "size": None})
    assert store.get_preferences("u_ana") == {
        "disliked_colors": ["amarelo"], "size": "M", "style": "minimalista"}
    assert store.get_preferences("u_ana__abc") == {"style": "esportivo"}


def test_state_roundtrip(tmp_path):
    store = ConversationStore(str(tmp_path / "c.db"))
    store.save_state("c1", {"products": [{"search_item_id": "p07", "name": "Jaqueta"}]})
    assert store.get_state("c1")["products"][0]["search_item_id"] == "p07"
    assert store.get_state("desconhecida") == {}

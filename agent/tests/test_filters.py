"""Filtros determinísticos de gênero e tamanho (RF-07)."""
from pipelines.search import (filter_products, product_genders, product_sizes,
                              requested_genders, requested_sizes)


def product(item_id: str, **fields: object) -> dict:
    data = {"search_item_id": item_id, "name": item_id, "price": 100.0,
            "description": "", "tags": []}
    data.update(fields)
    return data


def ids(products: list[dict]) -> list[str]:
    return [p["search_item_id"] for p in products]


GENDERED = [
    product("f", description="Modelagem feminino.", tags=["feminino"]),
    product("m", description="Modelagem masculino.", tags=["masculino"]),
    product("u", description="Modelagem unissex.", tags=["unissex"]),
]


def test_gender_comes_from_tool_fields_or_text():
    assert product_genders(product("a", gender="FEMALE")) == {"FEMALE"}
    assert product_genders(GENDERED[0]) == {"FEMALE"}
    assert product_genders(GENDERED[1]) == {"MALE"}
    assert product_genders(product("sem_info")) == {"UNISEX"}


def test_requested_gender_prefers_message_over_profile():
    assert requested_genders({"genders": ["FEMALE"]}, {"gender": "MALE"}) == {"FEMALE"}
    assert requested_genders({}, {"gender": "MALE"}) == {"MALE"}
    assert requested_genders({}, {}) == set()


def test_gender_filter_keeps_requested_and_unissex():
    assert ids(filter_products(GENDERED, {"genders": ["FEMALE"]}, {}, {})) == ["f", "u"]
    assert ids(filter_products(GENDERED, {"genders": ["MALE"]}, {}, {})) == ["m", "u"]
    assert ids(filter_products(GENDERED, {"genders": ["UNISEX"]}, {}, {})) == ["u"]


def test_profile_gender_is_used_when_message_is_silent():
    assert ids(filter_products(GENDERED, {}, {}, {"gender": "MALE"})) == ["m", "u"]


def test_gender_never_removes_every_candidate():
    only_male = [product("m", tags=["masculino"])]
    assert ids(filter_products(only_male, {"genders": ["FEMALE"]}, {}, {"gender": "FEMALE"})) == ["m"]


def test_size_is_read_from_tool_and_preferences():
    assert product_sizes(product("a", sizes=["P", "GG"])) == {"P", "GG"}
    assert product_sizes(product("b", size="M")) == {"M"}
    assert product_sizes(product("c", tags=["tamanho:G"])) == {"G"}
    assert product_sizes(product("d")) == set()
    assert requested_sizes({"sizes": ["G"]}, {"size": "M"}) == {"G"}
    assert requested_sizes({}, {"size": "M"}) == {"M"}


def test_size_filter_applies_only_to_products_with_data():
    products = [product("p", sizes=["P"]), product("m", sizes=["M"]), product("sem_info")]
    assert ids(filter_products(products, {"sizes": ["M"]}, {}, {})) == ["m", "sem_info"]
    assert ids(filter_products(products, {}, {"size": "P"}, {})) == ["p", "sem_info"]


def test_size_filter_is_skipped_when_catalog_has_no_size():
    products = [product("a"), product("b")]
    assert ids(filter_products(products, {}, {"size": "M"}, {})) == ["a", "b"]


def test_price_color_gender_and_size_filters_compose():
    products = [
        product("certo", price=200.0, tags=["feminino"], sizes=["M"],
                description="Modelagem feminino."),
        product("caro", price=500.0, tags=["feminino"], sizes=["M"],
                description="Modelagem feminino."),
        product("masculino", price=150.0, tags=["masculino"], sizes=["M"],
                description="Modelagem masculino."),
        product("outro_tamanho", price=180.0, tags=["feminino"], sizes=["G"],
                description="Modelagem feminino."),
        product("amarelo", price=190.0, tags=["feminino", "amarelo"], sizes=["M"],
                description="Modelagem feminino."),
    ]
    constraints = {"max_price": 300, "genders": ["FEMALE"], "sizes": ["M"]}
    assert ids(filter_products(products, constraints, {"disliked_colors": ["amarelo"]},
                               {"gender": "MALE"})) == ["certo"]

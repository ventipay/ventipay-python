"""
The generator reads a few shapes of an OpenAPI document, the ones the API's
own uses. On any other it stops: generating on would give a method with the
wrong parameters, or one that sends them to the wrong place.
"""

from __future__ import annotations

import ast
import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.generate import GenerationError, generate

Spec = dict[str, Any]

DOCUMENT: Spec = json.loads((Path(__file__).parent.parent / "openapi" / "venti.json").read_text(encoding="utf-8"))


def generate_with(change: Callable[[Spec], None]) -> Any:
    """The generation of the document after one change to it."""
    spec = copy.deepcopy(DOCUMENT)
    change(spec)
    return generate(spec)


def refused(message: str, change: Callable[[Spec], None]) -> None:
    with pytest.raises(GenerationError, match=message):
        generate_with(change)


def json_body(schema: Spec) -> Spec:
    return {"content": {"application/json": {"schema": schema}}}


def test_the_document_as_it_is_published_generates_code_that_python_reads() -> None:
    generated = generate_with(lambda spec: None)

    assert len(generated.operations) > 0
    for content in generated.files.values():
        ast.parse(content)


def test_a_credential_the_client_does_not_hold_stops_the_generation() -> None:
    def change(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["post"]["security"] = [{"OAuth2": []}]

    refused(r"POST /checkouts asks for OAuth2, which is not a credential the client sends", change)


def test_a_parameter_the_generator_would_drop_stops_the_generation() -> None:
    def on_the_path(spec: Spec) -> None:
        spec["paths"]["/checkouts/{id}"]["parameters"] = [{"name": "id", "in": "path", "required": True}]

    def by_reference(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["get"]["parameters"].append({"$ref": "#/components/parameters/Limit"})

    def in_a_header(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["get"]["parameters"].append({"name": "Venti-Version", "in": "header"})

    def next_to_a_form(spec: Spec) -> None:
        spec["paths"]["/disputes/{id}/upload"]["post"]["parameters"].append({"name": "expand", "in": "query"})

    refused("parameters declared on the path", on_the_path)
    refused("GET /checkouts has a parameter given by reference", by_reference)
    refused("neither in the path nor in the query", in_a_header)
    refused(r"POST /disputes/\{id\}/upload has query parameters next to a multipart body", next_to_a_form)


def test_a_parameter_named_as_an_argument_every_method_has_stops_the_generation() -> None:
    def in_the_query(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["get"]["parameters"].append({"name": "request_options", "in": "query"})

    def in_the_body(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["post"]["requestBody"] = json_body(
            {"type": "object", "properties": {"id": {"type": "string"}}}
        )

    # One named as an option of the request would be taken for it.
    def as_an_option(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["post"]["requestBody"]["content"]["application/json"]["schema"]["properties"][
            "idempotency_key"
        ] = {"type": "string"}

    refused("GET /checkouts has a parameter named request_options, which is an argument of every method", in_the_query)
    refused("POST /checkouts has a parameter named idempotency_key", as_an_option)
    refused("POST /checkouts has a parameter named id, which is an argument of every method", in_the_body)


def test_a_path_the_generator_would_skip_or_could_not_put_an_id_in_stops_the_generation() -> None:
    def by_reference(spec: Spec) -> None:
        spec["paths"]["/checkouts"] = {"$ref": "#/components/pathItems/Checkouts"}

    def two_ids(spec: Spec) -> None:
        spec["paths"]["/customers/{customer_id}/payment_methods/{id}"] = {
            "get": spec["paths"]["/payment_methods/{id}"]["get"]
        }

    refused("/checkouts is given by reference", by_reference)
    refused(r"only a single \{id\} path parameter is supported", two_ids)


def test_an_answer_the_generator_cannot_type_stops_the_generation() -> None:
    def another_status(spec: Spec) -> None:
        operation = spec["paths"]["/checkouts"]["post"]
        operation["responses"] = {"201": operation["responses"]["200"]}

    def by_reference(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["post"]["responses"]["200"] = {"$ref": "#/components/responses/Checkout"}

    # A list is walked page by page with GET: answered by anything else, it would be asked for the wrong way.
    def a_list_from_a_post(spec: Spec) -> None:
        spec["paths"]["/customers/search"] = {"post": {"responses": spec["paths"]["/customers"]["get"]["responses"]}}

    refused("POST /checkouts has an answer that is not a named schema under 200", another_status)
    refused("an answer that is not a named schema under 200", by_reference)
    refused("POST /customers/search has a list for an answer without being a GET", a_list_from_a_post)


def test_a_body_the_generator_would_not_send_or_would_send_wrong_stops_the_generation() -> None:
    def by_reference(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["post"]["requestBody"] = {"$ref": "#/components/requestBodies/Checkout"}

    def a_named_schema(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["post"]["requestBody"] = json_body({"$ref": "#/components/schemas/Checkout"})

    def another_format(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["post"]["requestBody"] = {"content": {"text/csv": {"schema": {"type": "string"}}}}

    def on_a_get(spec: Spec) -> None:
        spec["paths"]["/checkouts"]["get"]["requestBody"] = json_body(
            {"type": "object", "properties": {"status": {"type": "string"}}}
        )

    def in_both_places(spec: Spec) -> None:
        spec["paths"]["/subscriptions/{id}"]["delete"]["requestBody"] = json_body(
            {"type": "object", "properties": {"expand": {"type": "array"}}}
        )

    refused("a request body given by reference", by_reference)
    refused("not an object with its properties written out", a_named_schema)
    refused("neither application/json nor multipart/form-data", another_format)
    refused("GET /checkouts has a body on a GET", on_a_get)
    refused("expand both in the query and in the body", in_both_places)


def test_a_name_that_no_longer_has_an_operation_or_that_two_would_share_or_python_keeps_stops_the_generation() -> None:
    def an_override_left_behind(spec: Spec) -> None:
        del spec["paths"]["/checkouts/{id}/coupon"]

    # A second operation of the resource that answers a list from a path with nothing to name it by.
    def two_lists(spec: Spec) -> None:
        spec["paths"]["/banks/{id}"] = {"get": spec["paths"]["/banks"]["get"]}

    def a_keyword(spec: Spec) -> None:
        spec["paths"]["/customers/{id}/import"] = {"post": spec["paths"]["/customers/{id}"]["put"]}

    refused(
        r"OVERRIDES names operations the client has no method for.*POST /checkouts/\{id\}/coupon",
        an_override_left_behind,
    )

    def a_resource_python_cannot_name(spec: Spec) -> None:
        spec["paths"]["/payment-links"] = {"get": spec["paths"]["/banks"]["get"]}

    def a_resource_the_client_already_has(spec: Spec) -> None:
        spec["paths"]["/request"] = {"get": spec["paths"]["/banks"]["get"]}

    refused(r"Two operations would be banks\.list", two_lists)
    refused(r"would be customers\.import, which is not a name in Python", a_keyword)
    refused("GET /payment-links: payment-links cannot be the name of a resource", a_resource_python_cannot_name)
    refused("GET /request: request cannot be the name of a resource", a_resource_the_client_already_has)


def test_a_schema_the_generator_has_no_type_for_stops_the_generation() -> None:
    def an_unknown_type(spec: Spec) -> None:
        spec["components"]["schemas"]["Customer"]["properties"]["name"] = {"type": "decimal"}

    def a_list_inside_an_object(spec: Spec) -> None:
        spec["components"]["schemas"]["Customer"]["properties"]["payments"] = {
            "$ref": "#/components/schemas/PaymentList"
        }

    refused('Unknown JSON Schema type "decimal"', an_unknown_type)
    refused("is a list used inside another object", a_list_inside_an_object)


def test_a_field_of_a_form_the_client_could_not_send_stops_the_generation() -> None:
    def form(properties: Spec) -> Callable[[Spec], None]:
        def change(spec: Spec) -> None:
            schema = spec["paths"]["/disputes/{id}/upload"]["post"]["requestBody"]["content"]["multipart/form-data"]
            schema["schema"]["properties"].update(properties)

        return change

    message = r"POST /disputes/\{id\}/upload has a field of a form that is neither a string nor a file"
    refused(message, form({"amount": {"type": "integer"}}))
    refused(message, form({"tags": {"type": "array", "items": {"type": "string"}}}))
    refused(message, form({"receipt": {"$ref": "#/components/schemas/File"}}))
    generated = generate_with(form({"note": {"type": "string"}, "receipt": {"type": "string", "format": "binary"}}))
    assert 'split_multipart(params, ("files", "receipt"))' in generated.files["_resources.py"]


def test_a_union_inside_a_union_keeps_every_one_of_its_types() -> None:
    def change(spec: Spec) -> None:
        spec["components"]["schemas"]["Customer"]["properties"].update(
            {
                "a": {"anyOf": [{"type": "integer"}, {"type": "array", "items": {"type": ["string", "integer"]}}]},
                "b": {
                    "anyOf": [
                        {"type": "array", "items": {"type": ["string", "null"]}},
                        {"type": "object", "additionalProperties": {"type": ["string", "null"]}},
                        {"type": "null"},
                    ]
                },
                "c": {"anyOf": [{"enum": ["x | y", "z"]}, {"anyOf": [{"type": "string"}, {"type": "null"}]}]},
            }
        )

    types = generate_with(change).files["types.py"]

    ast.parse(types)
    assert "    a: NotRequired[int | list[str | int]]\n" in types
    assert "    b: NotRequired[list[str | None] | dict[str, str | None] | None]\n" in types
    assert '    c: NotRequired[Literal["x | y", "z"] | str | None]\n' in types

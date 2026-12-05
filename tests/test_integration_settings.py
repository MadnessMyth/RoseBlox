"""Tests for declarative integration settings schemas."""

import pytest

from roseblox.backend.integration_settings import (
    FIELD_TYPES,
    IntegrationSettingsError,
    validate_integration_config,
    validate_settings_schema,
)


def make_schema(*fields):
    return {"version": 1, "fields": list(fields)}


def make_field(key="example", field_type="string", default="value", **kwargs):
    return {
        "key": key,
        "label": key.replace("_", " ").title(),
        "type": field_type,
        "default": default,
        **kwargs,
    }


def test_supported_field_types_are_declared():
    assert FIELD_TYPES == {"boolean", "string", "integer", "choice", "keybind", "path"}


def test_empty_schema_is_valid():
    assert validate_settings_schema({"version": 1, "fields": []}) == {
        "version": 1,
        "fields": [],
    }


def test_schema_normalizes_field_labels_and_descriptions():
    schema = make_schema(
        {
            "key": "example",
            "label": " Example ",
            "type": "string",
            "default": "value",
            "description": "A description",
        }
    )

    result = validate_settings_schema(schema)

    assert result["fields"][0]["label"] == "Example"
    assert result["fields"][0]["description"] == "A description"


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (make_field("enabled", "boolean", True), True),
        (make_field("name", "string", "Player"), "Player"),
        (make_field("count", "integer", 3), 3),
        (
            make_field(
                "mode",
                "choice",
                "normal",
                choices=[
                    {"value": "normal", "label": "Normal"},
                    {"value": "advanced", "label": "Advanced"},
                ],
            ),
            "normal",
        ),
        (make_field("shortcut", "keybind", "Ctrl+K"), "Ctrl+K"),
        (make_field("folder", "path", "/tmp/example"), "/tmp/example"),
    ],
)
def test_all_field_types_accept_valid_defaults(field, expected):
    result = validate_settings_schema(make_schema(field))

    assert result["fields"][0]["default"] == expected


@pytest.mark.parametrize(
    "schema",
    [
        {},
        {"version": 1},
        {"version": 1, "fields": [], "extra": True},
        {"version": 2, "fields": []},
        {"version": True, "fields": []},
        {"version": "1", "fields": []},
        {"version": 1, "fields": {}},
    ],
)
def test_schema_rejects_invalid_top_level_values(schema):
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(schema)


@pytest.mark.parametrize(
    "field",
    [
        "not a mapping",
        {"label": "Missing key", "type": "string", "default": ""},
        {"key": "Bad Key", "label": "Bad key", "type": "string", "default": ""},
        {"key": "example", "label": "", "type": "string", "default": ""},
        {"key": "example", "label": "Example", "type": "unknown", "default": ""},
        {"key": "example", "label": "Example", "type": "string"},
        {
            "key": "example",
            "label": "Example",
            "type": "string",
            "default": "",
            "unsupported": True,
        },
    ],
)
def test_schema_rejects_invalid_field_definitions(field):
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(make_schema(field))


def test_schema_rejects_duplicate_field_keys():
    with pytest.raises(IntegrationSettingsError, match="Duplicate"):
        validate_settings_schema(
            make_schema(
                make_field("same"),
                make_field("same", default="other"),
            )
        )


@pytest.mark.parametrize("default", [0, 1, "true", None])
def test_boolean_requires_boolean_default(default):
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(make_schema(make_field("enabled", "boolean", default)))


@pytest.mark.parametrize("default", [True, 1.5, "3", None])
def test_integer_requires_integer_default(default):
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(make_schema(make_field("count", "integer", default)))


def test_integer_rejects_inverted_range():
    with pytest.raises(IntegrationSettingsError, match="inverted"):
        validate_settings_schema(
            make_schema(make_field("count", "integer", 5, minimum=10, maximum=1))
        )


@pytest.mark.parametrize(
    ("default", "minimum", "maximum"),
    [
        (0, 1, 10),
        (11, 1, 10),
    ],
)
def test_integer_rejects_default_outside_range(default, minimum, maximum):
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(
                make_field(
                    "count",
                    "integer",
                    default,
                    minimum=minimum,
                    maximum=maximum,
                )
            )
        )


def test_integer_rejects_boolean_constraints():
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(make_field("count", "integer", 3, minimum=True))
        )


def test_string_rejects_default_outside_length_range():
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(make_field("name", "string", "x", min_length=2))
        )


def test_string_rejects_inverted_length_range():
    with pytest.raises(IntegrationSettingsError, match="inverted"):
        validate_settings_schema(
            make_schema(
                make_field("name", "string", "hello", min_length=10, max_length=2)
            )
        )


def test_string_rejects_negative_length_constraint():
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(make_field("name", "string", "hello", min_length=-1))
        )


def test_choice_requires_non_empty_choices():
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(make_field("mode", "choice", "normal", choices=[]))
        )


def test_choice_rejects_duplicate_values():
    with pytest.raises(IntegrationSettingsError, match="duplicate"):
        validate_settings_schema(
            make_schema(
                make_field(
                    "mode",
                    "choice",
                    "normal",
                    choices=[
                        {"value": "normal", "label": "Normal"},
                        {"value": "normal", "label": "Also normal"},
                    ],
                )
            )
        )


def test_choice_rejects_default_not_in_choices():
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(
                make_field(
                    "mode",
                    "choice",
                    "missing",
                    choices=[{"value": "normal", "label": "Normal"}],
                )
            )
        )


def test_choice_normalizes_labels():
    result = validate_settings_schema(
        make_schema(
            make_field(
                "mode",
                "choice",
                "normal",
                choices=[{"value": "normal", "label": " Normal "}],
            )
        )
    )

    assert result["fields"][0]["choices"] == [{"value": "normal", "label": "Normal"}]


def test_config_uses_schema_defaults_when_keys_are_missing():
    schema = make_schema(
        make_field("enabled", "boolean", True),
        make_field("count", "integer", 3),
    )

    assert validate_integration_config(schema, {}) == {}


def test_config_accepts_valid_values():
    schema = make_schema(
        make_field("enabled", "boolean", True),
        make_field("count", "integer", 3, minimum=1, maximum=10),
        make_field(
            "mode",
            "choice",
            "normal",
            choices=[
                {"value": "normal", "label": "Normal"},
                {"value": "advanced", "label": "Advanced"},
            ],
        ),
    )
    config = {
        "enabled": False,
        "count": 7,
        "mode": "advanced",
    }

    assert validate_integration_config(schema, config) == config


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (make_field("enabled", "boolean", True), 1),
        (make_field("count", "integer", 3), True),
        (make_field("name", "string", "Player"), 123),
        (make_field("shortcut", "keybind", "Ctrl+K"), None),
        (make_field("folder", "path", "/tmp"), 123),
        (
            make_field(
                "mode",
                "choice",
                "normal",
                choices=[{"value": "normal", "label": "Normal"}],
            ),
            "unknown",
        ),
    ],
)
def test_config_rejects_wrong_value_types(field, value):
    with pytest.raises(IntegrationSettingsError):
        validate_integration_config(
            make_schema(field),
            {field["key"]: value},
        )


def test_config_rejects_integer_outside_range():
    schema = make_schema(make_field("count", "integer", 3, minimum=1, maximum=5))

    with pytest.raises(IntegrationSettingsError):
        validate_integration_config(schema, {"count": 6})


def test_config_rejects_string_outside_length_range():
    schema = make_schema(
        make_field("name", "string", "Player", min_length=2, max_length=8)
    )

    with pytest.raises(IntegrationSettingsError):
        validate_integration_config(schema, {"name": "A" * 9})


def test_config_preserves_unknown_keys():
    schema = make_schema(make_field("enabled", "boolean", False))
    config = {
        "enabled": True,
        "future_setting": {"nested": [1, 2, 3]},
    }

    result = validate_integration_config(schema, config)

    assert result == config
    assert result["future_setting"] == {"nested": [1, 2, 3]}


def test_config_rejects_non_mapping():
    schema = make_schema()

    with pytest.raises(IntegrationSettingsError):
        validate_integration_config(schema, None)


@pytest.mark.parametrize("version", [1.0, True, "1", None])
def test_schema_rejects_non_integer_versions(version):
    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema({"version": version, "fields": []})


@pytest.mark.parametrize("field_type", [[], {}, None, 1])
def test_schema_rejects_non_string_field_types(field_type):
    field = make_field("example")
    field["type"] = field_type

    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(make_schema(field))


def test_schema_rejects_non_string_field_property_names():
    field = make_field("example")
    field[123] = "invalid"

    with pytest.raises(IntegrationSettingsError, match="property names"):
        validate_settings_schema(make_schema(field))


@pytest.mark.parametrize(
    ("field_type", "constraint"),
    [
        ("integer", {"minimum": None}),
        ("integer", {"maximum": None}),
        ("string", {"min_length": None}),
        ("string", {"max_length": None}),
    ],
)
def test_schema_rejects_none_constraints(field_type, constraint):
    default = 3 if field_type == "integer" else "value"

    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(make_field("example", field_type, default, **constraint))
        )


@pytest.mark.parametrize(
    ("field_type", "default", "constraint"),
    [
        ("boolean", True, {"minimum": 0}),
        ("boolean", True, {"choices": []}),
        ("string", "value", {"choices": []}),
        ("integer", 3, {"min_length": 1}),
        ("choice", "normal", {"minimum": 1}),
    ],
)
def test_schema_rejects_incompatible_field_properties(field_type, default, constraint):
    if field_type == "choice":
        constraint["choices"] = [{"value": "normal", "label": "Normal"}]

    with pytest.raises(IntegrationSettingsError):
        validate_settings_schema(
            make_schema(make_field("example", field_type, default, **constraint))
        )


def test_config_preserves_unknown_saved_keys():
    schema = make_schema(make_field("enabled", "boolean", True))
    config = {
        "enabled": False,
        "future_setting": {"custom": "value"},
    }

    assert validate_integration_config(schema, config) == config

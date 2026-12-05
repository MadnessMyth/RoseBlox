"""Validation for declarative third-party integration settings."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

SCHEMA_VERSION = 1

FIELD_TYPES = frozenset(
    {
        "boolean",
        "string",
        "integer",
        "choice",
        "keybind",
        "path",
    }
)

_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class IntegrationSettingsError(ValueError):
    """An integration settings schema or configuration is invalid."""


def validate_settings_schema(schema: Mapping[str, object]) -> dict[str, object]:
    """Validate and normalize a version-1 declarative settings schema."""
    if not isinstance(schema, Mapping):
        raise IntegrationSettingsError("Settings schema must be a mapping.")

    if set(schema) != {"version", "fields"}:
        raise IntegrationSettingsError(
            "Settings schema must contain only 'version' and 'fields'."
        )

    version = schema["version"]
    if (
        not isinstance(version, int)
        or isinstance(version, bool)
        or version != SCHEMA_VERSION
    ):
        raise IntegrationSettingsError(
            f"Unsupported settings schema version: {version!r}."
        )

    fields = schema["fields"]
    if not isinstance(fields, (list, tuple)):
        raise IntegrationSettingsError("Settings schema fields must be a list.")

    normalized_fields: list[dict[str, object]] = []
    seen_keys: set[str] = set()

    for index, raw_field in enumerate(fields):
        prefix = f"Settings field {index + 1}"

        if not isinstance(raw_field, Mapping):
            raise IntegrationSettingsError(f"{prefix} must be a mapping.")

        field = dict(raw_field)
        if any(not isinstance(name, str) for name in field):
            raise IntegrationSettingsError(f"{prefix} property names must be strings.")

        allowed = {
            "key",
            "label",
            "type",
            "description",
            "default",
            "minimum",
            "maximum",
            "min_length",
            "max_length",
            "choices",
        }
        unknown = set(field) - allowed
        if unknown:
            raise IntegrationSettingsError(
                f"{prefix} contains unsupported properties: "
                f"{', '.join(sorted(unknown))}."
            )

        key = field.get("key")
        if not isinstance(key, str) or not _KEY_PATTERN.fullmatch(key):
            raise IntegrationSettingsError(f"{prefix} has an invalid key.")
        if key in seen_keys:
            raise IntegrationSettingsError(f"Duplicate settings field key: {key!r}.")
        seen_keys.add(key)

        label = field.get("label")
        if not isinstance(label, str) or not label.strip():
            raise IntegrationSettingsError(
                f"Settings field {key!r} needs a non-empty label."
            )

        field_type = field.get("type")
        if not isinstance(field_type, str) or field_type not in FIELD_TYPES:
            raise IntegrationSettingsError(
                f"Settings field {key!r} has an unsupported type."
            )

        type_properties = {
            "boolean": set(),
            "integer": {"minimum", "maximum"},
            "string": {"min_length", "max_length"},
            "keybind": {"min_length", "max_length"},
            "path": {"min_length", "max_length"},
            "choice": {"choices"},
        }

        invalid_properties = (
            set(field) - {"key", "label", "type", "description", "default"}
        ) - type_properties[field_type]

        if invalid_properties:
            raise IntegrationSettingsError(
                f"Settings field {key!r} has properties that do not apply "
                f"to type {field_type!r}: {', '.join(sorted(invalid_properties))}."
            )

        description = field.get("description", "")
        if not isinstance(description, str):
            raise IntegrationSettingsError(
                f"Settings field {key!r} description must be a string."
            )

        if "default" not in field:
            raise IntegrationSettingsError(
                f"Settings field {key!r} must define a default."
            )

        default = field["default"]

        if field_type == "boolean":
            if not isinstance(default, bool):
                raise IntegrationSettingsError(
                    f"Settings field {key!r} default must be boolean."
                )

        elif field_type == "integer":
            if isinstance(default, bool) or not isinstance(default, int):
                raise IntegrationSettingsError(
                    f"Settings field {key!r} default must be an integer."
                )

            minimum = field.get("minimum")
            maximum = field.get("maximum")

            for name in ("minimum", "maximum"):
                if name in field and (
                    isinstance(field[name], bool) or not isinstance(field[name], int)
                ):
                    raise IntegrationSettingsError(
                        f"Settings field {key!r} {name} must be an integer."
                    )

            if minimum is not None and maximum is not None and minimum > maximum:
                raise IntegrationSettingsError(
                    f"Settings field {key!r} has an inverted integer range."
                )
            if minimum is not None and default < minimum:
                raise IntegrationSettingsError(
                    f"Settings field {key!r} default is below its minimum."
                )
            if maximum is not None and default > maximum:
                raise IntegrationSettingsError(
                    f"Settings field {key!r} default is above its maximum."
                )

        elif field_type in {"string", "keybind", "path"}:
            if not isinstance(default, str):
                raise IntegrationSettingsError(
                    f"Settings field {key!r} default must be a string."
                )

            minimum = field.get("min_length", 0)
            maximum = field.get("max_length")

            for name in ("min_length", "max_length"):
                if name in field and (
                    isinstance(field[name], bool)
                    or not isinstance(field[name], int)
                    or field[name] < 0
                ):
                    raise IntegrationSettingsError(
                        f"Settings field {key!r} {name} must be a non-negative integer."
                    )

            if maximum is not None and minimum > maximum:
                raise IntegrationSettingsError(
                    f"Settings field {key!r} has an inverted length range."
                )

            if len(default) < minimum or (
                maximum is not None and len(default) > maximum
            ):
                raise IntegrationSettingsError(
                    f"Settings field {key!r} default violates its length constraints."
                )

        elif field_type == "choice":
            choices = field.get("choices")
            if not isinstance(choices, (list, tuple)) or not choices:
                raise IntegrationSettingsError(
                    f"Settings field {key!r} needs at least one choice."
                )

            values: set[str] = set()
            normalized_choices: list[dict[str, str]] = []

            for choice in choices:
                if not isinstance(choice, Mapping):
                    raise IntegrationSettingsError(
                        f"Settings field {key!r} choices must be mappings."
                    )

                if set(choice) != {"value", "label"}:
                    raise IntegrationSettingsError(
                        f"Settings field {key!r} choices need value and label."
                    )

                value = choice["value"]
                choice_label = choice["label"]

                if not isinstance(value, str) or not value:
                    raise IntegrationSettingsError(
                        f"Settings field {key!r} choice values must be "
                        "non-empty strings."
                    )
                if value in values:
                    raise IntegrationSettingsError(
                        f"Settings field {key!r} has duplicate choice values."
                    )
                if not isinstance(choice_label, str) or not choice_label.strip():
                    raise IntegrationSettingsError(
                        f"Settings field {key!r} choice labels must be "
                        "non-empty strings."
                    )

                values.add(value)
                normalized_choices.append(
                    {
                        "value": value,
                        "label": choice_label.strip(),
                    }
                )

            if not isinstance(default, str) or default not in values:
                raise IntegrationSettingsError(
                    f"Settings field {key!r} default must match one of its choices."
                )

            field["choices"] = normalized_choices

        normalized = {
            "key": key,
            "label": label.strip(),
            "type": field_type,
            "description": description,
            "default": default,
        }

        for name in ("minimum", "maximum", "min_length", "max_length", "choices"):
            if name in field:
                normalized[name] = field[name]

        normalized_fields.append(normalized)

    return {
        "version": SCHEMA_VERSION,
        "fields": normalized_fields,
    }


def validate_integration_config(
    schema: Mapping[str, object],
    config: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate known values while preserving unknown saved configuration keys."""
    normalized_schema = validate_settings_schema(schema)

    if not isinstance(config, Mapping):
        raise IntegrationSettingsError("Integration configuration must be a mapping.")

    result = dict(config)

    for field in normalized_schema["fields"]:
        key = field["key"]
        if key not in config:
            continue

        value = config[key]
        field_type = field["type"]

        if field_type == "boolean":
            valid = isinstance(value, bool)
        elif field_type == "integer":
            valid = isinstance(value, int) and not isinstance(value, bool)
            if valid and "minimum" in field:
                valid = value >= field["minimum"]
            if valid and "maximum" in field:
                valid = value <= field["maximum"]
        elif field_type in {"string", "keybind", "path"}:
            valid = isinstance(value, str)
            if valid and len(value) < field.get("min_length", 0):
                valid = False
            if valid and field.get("max_length") is not None:
                valid = len(value) <= field["max_length"]
        elif field_type == "choice":
            valid = isinstance(value, str) and value in {
                choice["value"] for choice in field["choices"]
            }
        else:
            valid = False

        if not valid:
            raise IntegrationSettingsError(
                f"Saved value for integration setting {key!r} is invalid."
            )

    return result

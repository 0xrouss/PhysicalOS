"""Validate device-declared contracts without fetching external schemas."""

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable

from .storage import Problem, packed


DRAFT = Draft202012Validator.META_SCHEMA["$id"]


def check_schema(schema, field):
    try:
        if len(packed(schema).encode()) > 16_384:
            raise ValueError("schema exceeds 16 KiB")
        if isinstance(schema, dict) and schema.get("$schema", DRAFT) != DRAFT:
            raise ValueError("expected JSON Schema Draft 2020-12")
        Draft202012Validator.check_schema(schema)
    except (SchemaError, ValueError, RecursionError) as error:
        raise Problem("INVALID_ARGUMENT", f"{field} must be a valid Draft 2020-12 schema (up to 16 KiB)", status=422) from error


def validate_instance(schema, instance, field):
    try:
        # An explicit registry disables jsonschema's legacy automatic URL retrieval.
        Draft202012Validator(schema, registry=Registry()).validate(instance)
    except ValidationError as error:
        path = ".".join(str(part) for part in error.absolute_path)
        raise Problem("INVALID_ARGUMENT", f"{field}{'.' + path if path else ''} does not match its declared schema"[:500],
                      status=422) from error
    except (Unresolvable, RecursionError, ValueError) as error:
        raise Problem("INVALID_ARGUMENT", f"{field} schema cannot be evaluated", status=422) from error

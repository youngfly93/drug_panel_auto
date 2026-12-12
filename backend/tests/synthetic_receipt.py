"""Versioned synthetic delivery evidence for fake bridge / endpoint tests."""
from functools import lru_cache

from reportgen.core.case_result import fingerprint
from reportgen.core.enhancer_registry import get_panel_registry

from app.services.delivery_integrity import current_version


@lru_cache
def synthetic_case(project="crc_358_msi"):
    key = get_panel_registry().get(project).package.default_template_id
    data = {
        **current_version(project, key),
        "schema_version": "1.0",
        "input_sha256": fingerprint("synthetic input"),
        "effective_input_sha256": fingerprint("synthetic form"),
        "result_sha256": fingerprint("synthetic result"),
    }
    return {**data, "id": fingerprint(data)}

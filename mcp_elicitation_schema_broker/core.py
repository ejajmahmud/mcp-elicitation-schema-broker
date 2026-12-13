"""Core MCP Elicitation Form/URL validation and single-use TTL state machine."""
import re
import secrets
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse


ALLOWED_FORM_PRIMITIVES: Tuple[str, ...] = ("string", "number", "integer", "boolean")
ALLOWED_ACTIONS: Tuple[str, ...] = ("accept", "decline", "cancel")
ALLOWED_STRING_FORMATS: Tuple[str, ...] = ("email", "uri", "date", "date-time")
SECRET_FIELD_RE = re.compile(
    r"(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|ssn|cvv|credit[_-]?card|pin|bearer)",
    re.IGNORECASE,
)


class ElicitationError(Exception):
    """Raised when elicitation schema, mode routing, or lifecycle transition fails."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ElicitationRequest:
    """Tracked pending MCP elicitation request."""

    elicitation_id: str
    mode: str
    message: str
    requested_schema: Optional[Dict[str, Any]]
    url: Optional[str]
    created_at: float
    expires_at: float
    status: str = "pending"


@dataclass(frozen=True)
class ElicitationResolution:
    """Resolved outcome for an MCP elicitation request."""

    elicitation_id: str
    mode: str
    action: str
    content: Optional[Dict[str, Any]]
    resolved_at: float


def validate_form_schema(schema: Dict[str, Any]) -> None:
    """Enforce MCP Elicitation Form Mode primitive-only schema and block credential fields."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ElicitationError("invalid_schema", "Form Mode requestedSchema must be a JSON Schema object.")
    for forbidden_kw in ("$ref", "allOf", "anyOf", "oneOf", "not"):
        if forbidden_kw in schema:
            raise ElicitationError("invalid_schema", f"Form Mode disallows '{forbidden_kw}' composition.")

    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        raise ElicitationError("invalid_schema", "Form Mode requestedSchema must define non-empty 'properties'.")

    for prop_name, prop_def in properties.items():
        if not isinstance(prop_def, dict):
            raise ElicitationError("invalid_schema", f"Property '{prop_name}' schema must be an object.")
        if SECRET_FIELD_RE.search(prop_name) or str(prop_def.get("format", "")).lower() == "password":
            raise ElicitationError(
                "secret_in_form_mode",
                f"Credential/secret field '{prop_name}' is forbidden in Form Mode; use URL Mode OOB routing.",
            )
        p_type = prop_def.get("type")
        if p_type == "array":
            items = prop_def.get("items")
            if not isinstance(items, dict) or items.get("type") != "string" or not isinstance(items.get("enum"), list):
                raise ElicitationError(
                    "invalid_schema",
                    f"Array property '{prop_name}' in Form Mode is only allowed for multi-select string enums.",
                )
            continue
        if p_type not in ALLOWED_FORM_PRIMITIVES:
            raise ElicitationError(
                "invalid_schema",
                f"Property '{prop_name}' has disallowed type '{p_type}'; Form Mode allows primitives only.",
            )
        if p_type == "string" and "format" in prop_def:
            fmt = str(prop_def["format"])
            if fmt not in ALLOWED_STRING_FORMATS:
                raise ElicitationError("invalid_schema", f"Unsupported string format '{fmt}' on '{prop_name}'.")

    required = schema.get("required", [])
    if not isinstance(required, list) or any(r not in properties for r in required):
        raise ElicitationError("invalid_schema", "'required' must list valid keys present in 'properties'.")


def validate_oob_url(url: str) -> str:
    """Validate URL Mode out-of-band endpoint (HTTPS or loopback HTTP, no credential query leakage)."""
    if not isinstance(url, str) or not url.strip():
        raise ElicitationError("invalid_url", "URL Mode requires a non-empty target URL.")
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ElicitationError("invalid_url", "URL Mode target must include a valid host.")
    if scheme != "https" and not (scheme == "http" and host in ("localhost", "127.0.0.1", "::1")):
        raise ElicitationError("insecure_url", "URL Mode requires HTTPS (or loopback HTTP for local testing).")
    if parsed.username or parsed.password:
        raise ElicitationError("credential_in_url", "Embedded userinfo credentials in OOB URL are forbidden.")
    return url.strip()


def validate_response_content(schema: Dict[str, Any], content: Any) -> Dict[str, Any]:
    """Validate user-submitted Form Mode payload against requestedSchema."""
    if not isinstance(content, dict):
        raise ElicitationError("invalid_response", "Accepted Form Mode elicitation requires a JSON object content.")
    properties = schema["properties"]
    for req_key in schema.get("required", []):
        if req_key not in content or content[req_key] is None:
            raise ElicitationError("missing_required_field", f"Required field '{req_key}' missing in elicitation response.")

    for key, val in content.items():
        if key not in properties:
            raise ElicitationError("unexpected_field", f"Unexpected field '{key}' not in requestedSchema.")
        p_def = properties[key]
        p_type = p_def["type"]
        if p_type == "string":
            if not isinstance(val, str):
                raise ElicitationError("type_mismatch", f"Field '{key}' must be string.")
            if "minLength" in p_def and len(val) < int(p_def["minLength"]):
                raise ElicitationError("constraint_violation", f"Field '{key}' shorter than minLength.")
            if "maxLength" in p_def and len(val) > int(p_def["maxLength"]):
                raise ElicitationError("constraint_violation", f"Field '{key}' exceeds maxLength.")
            if "enum" in p_def and val not in p_def["enum"]:
                raise ElicitationError("enum_mismatch", f"Field '{key}' value '{val}' not in enum.")
        elif p_type == "boolean":
            if not isinstance(val, bool):
                raise ElicitationError("type_mismatch", f"Field '{key}' must be boolean.")
        elif p_type == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise ElicitationError("type_mismatch", f"Field '{key}' must be integer.")
            if "minimum" in p_def and val < p_def["minimum"]:
                raise ElicitationError("constraint_violation", f"Field '{key}' below minimum.")
            if "maximum" in p_def and val > p_def["maximum"]:
                raise ElicitationError("constraint_violation", f"Field '{key}' above maximum.")
        elif p_type == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ElicitationError("type_mismatch", f"Field '{key}' must be number.")
            if "minimum" in p_def and val < p_def["minimum"]:
                raise ElicitationError("constraint_violation", f"Field '{key}' below minimum.")
            if "maximum" in p_def and val > p_def["maximum"]:
                raise ElicitationError("constraint_violation", f"Field '{key}' above maximum.")
        elif p_type == "array":
            allowed = set(p_def["items"]["enum"])
            if not isinstance(val, list) or any((not isinstance(item, str) or item not in allowed) for item in val):
                raise ElicitationError("enum_mismatch", f"Array field '{key}' contains invalid enum selection.")
    return dict(content)


class McpElicitationBroker:
    """Manages MCP Elicitation request validation, TTL expiry, and single-use resolution."""

    def __init__(self, default_ttl_seconds: float = 300.0) -> None:
        if default_ttl_seconds <= 0:
            raise ValueError("default_ttl_seconds must be positive")
        self.default_ttl_seconds = default_ttl_seconds
        self._requests: Dict[str, ElicitationRequest] = {}

    def create_request(
        self,
        mode: str,
        message: str,
        requested_schema: Optional[Dict[str, Any]] = None,
        url: Optional[str] = None,
        elicitation_id: Optional[str] = None,
        ttl_seconds: Optional[float] = None,
        now: float = 0.0,
    ) -> ElicitationRequest:
        if not message or not message.strip():
            raise ElicitationError("invalid_message", "Elicitation message must be non-empty.")
        if mode not in ("form", "url"):
            raise ElicitationError("invalid_mode", f"Unsupported elicitation mode '{mode}'.")

        eid = elicitation_id or f"elicit_{secrets.token_urlsafe(16)}"
        if eid in self._requests:
            raise ElicitationError("duplicate_elicitation_id", f"Elicitation '{eid}' already exists.")

        if mode == "form":
            if requested_schema is None:
                raise ElicitationError("missing_schema", "Form Mode requires requested_schema.")
            validate_form_schema(requested_schema)
            clean_url = None
        else:
            if url is None:
                raise ElicitationError("missing_url", "URL Mode requires an OOB url.")
            clean_url = validate_oob_url(url)

        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds
        if ttl <= 0:
            raise ElicitationError("invalid_ttl", "TTL must be positive.")

        req = ElicitationRequest(
            elicitation_id=eid,
            mode=mode,
            message=message.strip(),
            requested_schema=requested_schema if mode == "form" else None,
            url=clean_url,
            created_at=now,
            expires_at=now + ttl,
        )
        self._requests[eid] = req
        return req

    def resolve_request(
        self,
        elicitation_id: str,
        action: str,
        content: Optional[Dict[str, Any]] = None,
        now: float = 0.0,
    ) -> ElicitationResolution:
        req = self._requests.get(elicitation_id)
        if req is None:
            raise ElicitationError("unknown_elicitation", f"Unknown elicitation '{elicitation_id}'.")
        if req.status != "pending":
            raise ElicitationError("already_resolved", f"Elicitation '{elicitation_id}' already '{req.status}'.")
        if now > req.expires_at:
            req.status = "expired"
            raise ElicitationError("elicitation_expired", f"Elicitation '{elicitation_id}' expired.")
        if action not in ALLOWED_ACTIONS:
            raise ElicitationError("invalid_action", f"Action '{action}' must be one of {ALLOWED_ACTIONS}.")

        validated_content: Optional[Dict[str, Any]] = None
        if action == "accept":
            if req.mode == "form":
                assert req.requested_schema is not None
                validated_content = validate_response_content(req.requested_schema, content)
            else:
                validated_content = None
        elif content is not None:
            raise ElicitationError("unexpected_content", f"Action '{action}' must not carry form content.")

        req.status = action
        return ElicitationResolution(
            elicitation_id=req.elicitation_id,
            mode=req.mode,
            action=action,
            content=validated_content,
            resolved_at=now,
        )

    def get_status(self, elicitation_id: str, now: float = 0.0) -> str:
        req = self._requests.get(elicitation_id)
        if req is None:
            raise ElicitationError("unknown_elicitation", f"Unknown elicitation '{elicitation_id}'.")
        if req.status == "pending" and now > req.expires_at:
            req.status = "expired"
        return req.status

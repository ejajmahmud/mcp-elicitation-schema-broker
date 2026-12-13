"""Unit tests for mcp_elicitation_schema_broker."""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from mcp_elicitation_schema_broker import (
    ElicitationError,
    McpElicitationBroker,
    validate_oob_url,
)
from mcp_elicitation_schema_broker.cli import main


class TestMcpElicitationSchemaBroker(unittest.TestCase):
    def setUp(self) -> None:
        self.broker = McpElicitationBroker(default_ttl_seconds=60.0)
        self.valid_schema = {
            "type": "object",
            "properties": {
                "region": {"type": "string", "enum": ["us-east1", "eu-west1"]},
                "replicas": {"type": "integer", "minimum": 1, "maximum": 10},
                "dry_run": {"type": "boolean"},
            },
            "required": ["region"],
        }

    def test_form_mode_roundtrip_and_single_use(self) -> None:
        req = self.broker.create_request(
            mode="form",
            message="Choose deployment region",
            requested_schema=self.valid_schema,
            now=10.0,
        )
        res = self.broker.resolve_request(
            req.elicitation_id,
            action="accept",
            content={"region": "us-east1", "replicas": 3, "dry_run": False},
            now=20.0,
        )
        self.assertEqual(res.action, "accept")
        self.assertEqual(res.content["replicas"], 3)

        with self.assertRaises(ElicitationError) as ctx:
            self.broker.resolve_request(req.elicitation_id, action="accept", content={"region": "us-east1"}, now=25.0)
        self.assertEqual(ctx.exception.code, "already_resolved")

    def test_blocks_secret_fields_and_nested_objects_in_form_mode(self) -> None:
        with self.assertRaises(ElicitationError) as sec_ctx:
            self.broker.create_request(
                mode="form",
                message="Enter API key",
                requested_schema={
                    "type": "object",
                    "properties": {"openai_api_key": {"type": "string"}},
                    "required": ["openai_api_key"],
                },
            )
        self.assertEqual(sec_ctx.exception.code, "secret_in_form_mode")

        with self.assertRaises(ElicitationError) as nested_ctx:
            self.broker.create_request(
                mode="form",
                message="Enter config",
                requested_schema={
                    "type": "object",
                    "properties": {"nested": {"type": "object", "properties": {"a": {"type": "string"}}}},
                },
            )
        self.assertEqual(nested_ctx.exception.code, "invalid_schema")

    def test_url_mode_and_expiry(self) -> None:
        self.assertEqual(validate_oob_url("https://auth.example.com/consent"), "https://auth.example.com/consent")
        with self.assertRaises(ElicitationError):
            validate_oob_url("http://remote.example.com/consent")
        with self.assertRaises(ElicitationError):
            validate_oob_url("https://user:pass@auth.example.com/consent")

        req = self.broker.create_request(
            mode="url",
            message="Complete OAuth consent in browser",
            url="https://auth.example.com/consent",
            ttl_seconds=30.0,
            now=100.0,
        )
        with self.assertRaises(ElicitationError) as exp_ctx:
            self.broker.resolve_request(req.elicitation_id, action="accept", now=131.0)
        self.assertEqual(exp_ctx.exception.code, "elicitation_expired")
        self.assertEqual(self.broker.get_status(req.elicitation_id, now=131.0), "expired")

    def test_cli_modes(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--mode", "form"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(buf.getvalue())["status"], "ok")

        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            fail_code = main(["--mode", "form", "--schema-json", '{"type":"object","properties":{"password":{"type":"string"}}}'])
        self.assertEqual(fail_code, 1)


if __name__ == "__main__":
    unittest.main()

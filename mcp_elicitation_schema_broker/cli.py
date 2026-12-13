"""CLI entrypoint for mcp-elicitation-schema-broker."""
import argparse
import json
import sys
from typing import List, Optional

from .core import ElicitationError, McpElicitationBroker


DEFAULT_SCHEMA = {
    "type": "object",
    "properties": {
        "environment": {"type": "string", "enum": ["staging", "production"]},
        "confirm": {"type": "boolean"},
    },
    "required": ["environment", "confirm"],
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mcp-elicitation-schema-broker",
        description="Validate MCP Elicitation Form/URL requests and single-use resolutions.",
    )
    parser.add_argument("--mode", choices=["form", "url"], default="form", help="Elicitation mode")
    parser.add_argument("--message", default="Confirm target deployment environment", help="User prompt message")
    parser.add_argument("--schema-json", default=None, help="JSON string for requestedSchema in form mode")
    parser.add_argument("--response-json", default='{"environment":"staging","confirm":true}', help="JSON string for user content")
    parser.add_argument("--url", default="https://auth.example.com/oauth/authorize", help="OOB URL for url mode")
    parser.add_argument("--action", choices=["accept", "decline", "cancel"], default="accept", help="Resolution action")
    args = parser.parse_args(argv)

    broker = McpElicitationBroker(default_ttl_seconds=120.0)
    try:
        schema = json.loads(args.schema_json) if args.schema_json else DEFAULT_SCHEMA
        req = broker.create_request(
            mode=args.mode,
            message=args.message,
            requested_schema=schema if args.mode == "form" else None,
            url=args.url if args.mode == "url" else None,
            now=100.0,
        )
        content = json.loads(args.response_json) if (args.mode == "form" and args.action == "accept") else None
        res = broker.resolve_request(req.elicitation_id, action=args.action, content=content, now=105.0)
        print(
            json.dumps(
                {
                    "status": "ok",
                    "elicitation_id": res.elicitation_id,
                    "mode": res.mode,
                    "action": res.action,
                    "content": res.content,
                },
                indent=2,
            )
        )
        return 0
    except (ElicitationError, json.JSONDecodeError) as exc:
        code = exc.code if isinstance(exc, ElicitationError) else "invalid_json"
        msg = exc.message if isinstance(exc, ElicitationError) else str(exc)
        print(json.dumps({"status": "error", "code": code, "message": msg}, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

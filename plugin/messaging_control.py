import argparse
import json
import sys

from backend import client
from messaging_runtime import message_payload


def main():
    parser = argparse.ArgumentParser(description="JARVIS messaging discovery and review-only preparation; no send command")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("accounts")
    chats = commands.add_parser("chats")
    chats.add_argument("account_id")
    chats.add_argument("query", nargs="?", default="")
    commands.add_parser("prepare")
    arguments = parser.parse_args()
    try:
        if arguments.command == "accounts":
            result = client("messaging-list")
        elif arguments.command == "chats":
            result = client("messaging-query", json.dumps({"account_id": arguments.account_id, "query": arguments.query}))
        else:
            payload = message_payload(sys.stdin.read(24001))
            result = client("messaging-stage", json.dumps(payload, ensure_ascii=False))
        if "request_error" in result:
            result = {"ok": False, "error": result["request_error"]}
    except (OSError, ValueError, RuntimeError):
        result = {"ok": False, "error": "Messaging request failed. Check account setup and the current request state. Nothing was sent by this helper."}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

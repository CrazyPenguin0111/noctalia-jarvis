"""Copy a displayed reply without putting its contents in process arguments."""
import json
from pathlib import Path
import subprocess
import sys


def copy_reply(state, conversation, count, index):
    history = state["history"]
    if (state["conversation_id"] != conversation or state["conversation_message_count"] != count
            or not 1 <= index <= len(history)):
        raise ValueError("Conversation changed")
    message = history[index - 1]
    text = message["content"]
    if message["role"] != "assistant" or not isinstance(text, str) or not text:
        raise ValueError("Not a reply")
    subprocess.run(["/usr/bin/wl-copy", "--type", "text/plain;charset=utf-8"],
                   input=text.encode("utf-8"), stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True, timeout=5)


if __name__ == "__main__":
    try:
        path = Path.home() / ".local/state/noctalia-jarvis/status.json"
        copy_reply(json.loads(path.read_bytes()), sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        sys.exit(1)

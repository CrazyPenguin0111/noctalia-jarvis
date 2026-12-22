#!/usr/bin/env python3
from pathlib import Path
import subprocess
import sys
import tempfile

import providers


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("openai", "google", "claude"):
        raise SystemExit("Choose openai, google, or claude.")
    provider = sys.argv[1]
    print("J.A.R.V.I.S — official AI account sign-in\n", flush=True)
    print("Your account credentials stay with the provider's official CLI, not the widget.\n", flush=True)
    if provider == "google":
        print("Select Sign in with Google. If already signed in, use /auth to change accounts.", flush=True)
        print("After signing in, type /quit to return to J.A.R.V.I.S.\n", flush=True)
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-login-") as directory:
            command = providers.login_argv(provider)
            environment = providers.login_environment(provider)
            result = subprocess.run(command, env=environment, cwd=Path(directory))
            returncode = result.returncode
    except (OSError, ValueError, RuntimeError) as error:
        print("Unable to start sign-in: " + str(error), flush=True)
        returncode = 1
    except KeyboardInterrupt:
        print("\nSign-in cancelled.", flush=True)
        returncode = 130
    print("\nReturn to J.A.R.V.I.S settings and check the account status.", flush=True)
    try:
        from backend import client
        client("accounts")
    except (OSError, ValueError, RuntimeError):
        pass
    try:
        input("Press Enter to close this window. ")
    except (EOFError, KeyboardInterrupt):
        pass
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())

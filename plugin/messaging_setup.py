from pathlib import Path
import subprocess
import sys


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"gmail", "outlook", "teams", "beeper"}:
        raise SystemExit("Choose gmail, outlook, teams or beeper.")
    print("JARVIS — private messaging account setup\n", flush=True)
    print("Use your own registered OAuth app for Google/Microsoft. Sign-in happens with the provider.", flush=True)
    print("Beeper must be running with its Desktop API enabled. Paste its API token only into this terminal.", flush=True)
    print("Do not paste passwords, client files or tokens into JARVIS chat. No messages are sent during setup.\n", flush=True)
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).with_name("messaging_auth.py")), "connect", sys.argv[1]])
        returncode = result.returncode
    except OSError:
        print("Account setup could not start. Check the installed dependencies.", flush=True)
        returncode = 1
    except KeyboardInterrupt:
        print("\nSetup cancelled.", flush=True)
        returncode = 130
    print("\nReturn to JARVIS → Messaging → Refresh accounts to check the result.", flush=True)
    try:
        input("Press Enter to close this window. ")
    except (EOFError, KeyboardInterrupt):
        pass
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())

# J.A.R.V.I.S. for Noctalia

A voice and keyboard assistant for the Linux desktop. A native Luau dashboard connects to a Python service for local wake detection, transcription, speech synthesis and desktop controls. AI requests use the selected provider's CLI.

[User guide](plugin/README.md) · [Speech models](runtime/MODELS.md) · [AI providers](runtime/AI-CLI.md) · [Messaging setup](plugin/MESSAGING_SETUP.md)

## Source layout

This is a source snapshot, not a one-click installer. The running desktop uses separate copies of these files.

| Source | Installed location |
| --- | --- |
| [plugin/](plugin/) — widget, backend, tests and artwork | `~/.local/share/noctalia/plugins/jarvis/` |
| [runtime/](runtime/) — Python dependencies, model notes and CLI launchers | `~/.local/share/noctalia-jarvis/` |
| [bin/jarvis](bin/jarvis) — desktop commands | `~/.local/bin/jarvis` |
| [systemd/](systemd/) — user service | `~/.config/systemd/user/` |

The service expects a Python 3.12 virtual environment under the runtime directory. Install [the dependencies](runtime/requirements.txt) there and provision the speech models and provider tools separately. Keep the existing Noctalia plugin ID when configuring the widget.

## Development checks

From the repository root, with the runtime installed:

```sh
cd plugin
lua test_ui.lua
~/.local/share/noctalia-jarvis/venv/bin/python -m unittest discover -p 'test_*.py'
```

## Privacy

Account sessions, personal preferences, conversation history, calendars, downloaded models and third-party runtimes are not part of this repository. Keep them outside the checkout. Review the desktop access settings before enabling system actions.

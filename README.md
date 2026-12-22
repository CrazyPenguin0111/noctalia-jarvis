# J.A.R.V.I.S. for Noctalia

A voice and keyboard assistant for the Linux desktop. A native Luau dashboard connects to a Python service for local wake detection, transcription, speech synthesis and desktop controls. AI requests use the selected provider's CLI.

[User guide](plugin/README.md) · [Speech models](runtime/MODELS.md) · [AI providers](runtime/AI-CLI.md) · [Messaging setup](plugin/MESSAGING_SETUP.md)

## Fresh install

Use your normal Linux desktop account, not root. This installer is for a **fresh install only**, not an upgrade.

With Git and access to this repository, clone it and enter the project folder:

```sh
git clone https://github.com/CrazyPenguin0111/noctalia-jarvis.git
cd noctalia-jarvis
```

If you already have the source, open a terminal in the repository root instead.
Run the installer:

```sh
./install
```

Requires Noctalia with Luau plugin API 55 support, a running systemd user session,
Python 3, uv (or Python 3.12 with venv), curl, PipeWire's pw-record and pw-play,
ffmpeg and busctl. Run `./install --check` to check commands and the user session.
Use standard home directory paths. Package and model downloads require internet
and several GB of free space. Availability of Python wheels varies by architecture.

Setup creates a private Python environment, downloads and verifies the speech
models, copies the plugin and launcher, and enables and starts the user service
at login and immediately. It refuses existing installations. Rerun after a failed
dependency or model download to resume. For service errors check
`journalctl --user -u noctalia-jarvis.service`.

Enable **J.A.R.V.I.S** in Noctalia Settings → Plugins (restart Noctalia if not
listed). For AI chat install Codex, Gemini or Claude CLI on the service PATH
(e.g. ~/.local/bin), then select the provider and sign in through JARVIS Settings.
The installer does not install provider CLIs or change desktop permissions.

To verify the backend is running, run `systemctl --user is-active noctalia-jarvis.service`.
It should print `active`.

## Source layout

| Source | Installed location |
| --- | --- |
| [plugin/](plugin/) — widget, backend, tests and artwork | `~/.local/share/noctalia/plugins/jarvis/` |
| [runtime/](runtime/) — Python dependencies, model notes and CLI launchers | `~/.local/share/noctalia-jarvis/` |
| [bin/jarvis](bin/jarvis) — desktop commands | `~/.local/bin/jarvis` |
| [systemd/](systemd/) — user service | `~/.config/systemd/user/` |

The service uses Python 3.12. Keep the plugin ID `eugene/jarvis` unchanged.

## Development checks

From the repository root, with the runtime installed:

```sh
cd plugin
lua test_ui.lua
~/.local/share/noctalia-jarvis/venv/bin/python -m unittest discover -p 'test_*.py'
```

## Privacy

Account sessions, personal preferences, conversation history, calendars, downloaded models and third-party runtimes are not part of this repository. Keep them outside the checkout. Review the desktop access settings before enabling system actions.

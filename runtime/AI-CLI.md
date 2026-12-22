# J.A.R.V.I.S account integrations

Installed on December 19, 2026. Open J.A.R.V.I.S Settings to select a provider, sign in, refresh account status, and choose its model. The widget uses each provider's official CLI; it does not receive or store account passwords or copy credential contents.

## Installed versions

| Component | Version | Location |
| --- | --- | --- |
| OpenAI Codex | Existing system installation, preserved | `/usr/bin/codex` |
| Node.js | `24.24.0` | `~/.local/share/noctalia-jarvis/ai-cli/node/` |
| Google Gemini CLI | `@google/gemini-cli@0.74.1` | `~/.local/share/noctalia-jarvis/ai-cli/packages/` |
| Claude Code | `@anthropic-ai/claude-code@2.1.353` | `~/.local/share/noctalia-jarvis/ai-cli/packages/` |

Executable wrappers are `~/.local/share/noctalia-jarvis/ai-cli/bin/gemini` and `~/.local/share/noctalia-jarvis/ai-cli/bin/claude`. They select the private Node runtime. System Node, npm, and the existing Codex installation were not changed. Exact npm versions and resolved dependencies are recorded in `ai-cli/packages/package.json` and `ai-cli/packages/package-lock.json`.

The Node archive came from [the official Node.js release directory](https://nodejs.org/dist/v24.24.0/). Its SHA256 was verified against the published checksum: `e18f625c59096773a08eabc889e41a9b44a265478ca3ad36441b66f8216dde17` for `node-v24.24.0-linux-x64.tar.xz`. The npm packages follow [Google's installation instructions](https://geminicli.com/docs/get-started/installation/) and [Anthropic's npm installation instructions](https://code.claude.com/docs/en/setup#install-with-npm).

## Signing in

- **ChatGPT:** Settings opens `codex login`, retaining the existing Codex account store. [Official CLI command reference](https://learn.chatgpt.com/docs/developer-commands?surface=cli).
- **Google Gemini:** Settings opens the interactive Gemini CLI. Complete Sign in with Google in the browser, then type `/quit` to close the terminal session. Use `/auth` to change accounts. Gemini can use the cached account login for subsequent headless requests. [Official authentication instructions](https://geminicli.com/docs/get-started/authentication/).
- **Claude:** Settings opens `claude auth login`. Choose the Claude subscription account flow. [Official authentication instructions](https://code.claude.com/docs/en/authentication).

Provider eligibility, organization policies, model access, and usage quotas still apply. Claude account authentication requires an eligible Claude subscription or organization seat; the documented subscription options include Pro, Max, Ultra, Team, and Enterprise. Most individual Google accounts can sign in without a Cloud project, while company, school, and Workspace accounts can require one. This widget's account mode removes inherited API-key and alternative-provider routing variables from its child processes to avoid silently selecting separate API billing.

ChatGPT and Claude status comes from their official CLI status commands. Google has no comparable auth-status command in this installed version: the widget checks only whether a known login/account file exists and displays **Login detected; not verified**. A stale file or expired login can still require signing in again. CLI-reported sign-in does not guarantee model entitlement or remaining quota.

## Request limits

Provider processes generate only the reply and proposed bounded desktop actions. The widget validates those actions and executes them separately. App launches, websites/searches, and clipboard changes still require the widget's confirmation.

- Codex runs with ignored user configuration, a read-only sandbox, no shell/app/subagent tools, and no web search.
- Claude uses safe mode, an empty built-in tool list, denied MCP tools, strict MCP configuration, disabled hooks and slash commands, and no session persistence. Safe mode preserves account authentication; bare mode is deliberately not used because it excludes OAuth. [CLI reference](https://code.claude.com/docs/en/cli-reference).
- Gemini receives per-request settings with an empty built-in tool allowlist and disabled MCP, extensions, hooks, and skills, plus a wildcard deny policy. The settings force account OAuth authentication. [Configuration reference](https://geminicli.com/docs/reference/configuration/) and [policy reference](https://geminicli.com/docs/reference/policy-engine/).

Model presets use verified CLI aliases: Gemini `auto`, `pro`, `flash`, and `flash-lite`; Claude `sonnet`, `opus`, and `haiku`. Provider default omits the model override. Availability depends on the signed-in account. [Claude model aliases](https://code.claude.com/docs/en/model-config) and [Gemini model selection](https://geminicli.com/docs/cli/model/).

## Verification

The provider adapter has 16 passing isolated tests covering argument construction, tool restrictions, account status, environment filtering, model validation, response validation, and public errors. Both installed CLIs accept the request arguments in help mode. No Google or Claude OAuth flow or live model request was started during installation; those require the user's account sign-in.

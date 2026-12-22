# J.A.R.V.I.S for Noctalia

A native, centered desktop HUD with animated cyan reactor rings, local wake-phrase recognition, a British male AI voice, and your choice of OpenAI, Google, or Anthropic accounts.

## Use it

- Say **“Hey Jarvis, what is five times two?”** or **“Hey Jarvis, set the volume to 35 percent.”**
- **“Hey Jarvis” is the wake phrase.** Say the wake phrase and your request in one continuous sentence; you do not need to wait for the listening animation. Pausing after the wake phrase still works, with up to five seconds to begin your request. A short pause between “Hey” and “Jarvis” is also supported. Standalone “Jarvis,” “Hello Jarvis,” and “Okay Jarvis” are still rejected.
- Pause when finished; recording ends automatically. **Talk to J.A.R.V.I.S** also starts recording, and **Finish recording** sends it immediately.
- Click the **J.A.R.V.I.S icon** to open the conversation panel and keyboard input. Closing Chat leaves the widget running.
- **Wake on/off** controls background microphone listening. **Voice/Muted** controls spoken replies. Both preferences survive restarts.
- With **Wake on**, say **“Jarvis, stop”** (or **“Hey Jarvis, stop”**) while a reply is playing to stop that spoken reply. The displayed answer and history stay intact. This does not interrupt model thinking or system actions; use **Cancel** for those. Turning Wake off also disables the voice-stop microphone.
- **Cancel** stops recording, model requests, or speech. With system access off, app launches, targeted music controls, websites, web searches, and clipboard changes show an approval button first.

The reactor stays centered on the desktop across workspaces. While idle, it sits behind application windows and listens locally for “Hey Jarvis” when Wake is on. **Only the circular reactor** moves above normal app windows while listening to a request, transcribing, thinking, waiting for action approval, working, or speaking, then returns behind them. The surrounding dashboard and all its controls always remain behind app windows, even during an answer or approval. Neither reserves screen space nor captures the keyboard. Fullscreen applications and shell overlays may cover the reactor according to compositor rules. The optional desktop-only widget and bar button remain available as `eugene/jarvis:desktop` and `eugene/jarvis:bar`.

When a monitor reconnects, JARVIS rebinds its layers to the current display connector and recomputes their layout. It uses the focused connected display, falling back to the first available display. Explicitly hidden widgets and icon-only preferences stay unchanged; monitor recovery does not restart the voice backend.

The voice is an AI-generated British male voice in a J.A.R.V.I.S-inspired style, not a recording or clone of the film actor. It uses local Kokoro George with measured British pronunciation; Piper is available as a fallback. Full requests use local Whisper English transcription; the lightweight Vosk recognizer still handles background wake and speech-stop detection.

Spoken replies use a separate cleanup pass; displayed text, saved conversations and AI action data are unchanged. Markdown emphasis, headings and bullets are removed, links use their labels, and fenced code is left on screen instead of being read as syntax. Numeric units are expanded, for example `32°F` becomes “32 degrees Fahrenheit,” `12 mph` becomes “12 miles per hour,” and `16 GB` becomes “16 gigabytes.” Decimals, negative temperatures and ranges retain their meaning. Normal sentence punctuation remains as silent pause/intonation cues, rather than removing pauses and running sentences together. Both local voice engines use the same cleanup.

During spoken playback only, a separate local recognizer listens for the addressed stop command. It accepts no other requests, saves no audio or transcripts, and closes when playback stops, Wake is disabled, or the request is cancelled. A finalized result must end with confident, consecutive “Jarvis stop” words; preceding reply words do not hide the command. To avoid waiting for speaker audio to become silent, the playback-only listener can also stop speech when the exact pair remains stable in at least three audio-spaced partial results spanning 300 milliseconds. These playback-only candidates expire after 1.5 seconds and reset on correction or finalization; they never activate the normal wake listener or authorize actions.

Spoken instructions describe the stop phrase instead of voicing it verbatim to reduce self-triggering; the on-screen wording remains unchanged. The faster partial-text path is a limited cancellation heuristic, not reliable microphone verification, speaker recognition, or acoustic echo cancellation. Background audio can cause an unwanted speech stop, and loud speakers can mask the command. Offline synthetic checks recovered some overlapping commands, not all. Headphones or speaking clearly near the microphone work best; the on-screen **Cancel** button remains available.

## Appearance

The default is a 320-pixel cyan reactor surrounded by a desktop command center. The interface follows the supplied reference image with a slim navigation strip, centered greeting and reactor, and instrument panels on both sides. It uses the available desktop width without a dark backplate or wallpaper dimming. The transparent, circular logo uses original vector rings, radial ticks, lens highlights and a JARVIS wordmark. It rotates calmly while idle and accelerates and pulses while working. The central icon itself never has buttons or a rectangular background.

Click the reactor, then choose **gear → Appearance options**. Choose **Icon only** to hide all surrounding panels, or **Desktop dashboard** with **Show desktop dashboard** enabled to restore them. **Icon size** ranges from 120 to 480 logical pixels; the side panels leave room for the chosen size. The dashboard fits smaller screens automatically without changing the saved size preference. These settings persist through Noctalia. You can also use **Noctalia Settings → Plugins → J.A.R.V.I.S** or `noctalia msg settings-open-plugin eugene/jarvis`.

## Desktop dashboard

The cyan-on-dark desktop panels follow the supplied command-center screenshot and [public Skills UI Jarvis preview](https://skillsui.app/skills/jarvis), without paid assets or invented gauges:

- **System monitor:** one compact panel combines real CPU load/temperature/frequency, RAM usage, GPU load/temperature/VRAM, root-filesystem storage usage, and network receive/transmit rates. Select a metric to change its history graph. Graphs contain observed samples only. Missing sensors show unavailable, not invented zeroes. Network graphs auto-scale to recent throughput peaks, not a fabricated link-capacity percentage. GPU polling is requested only while the dashboard is visible.
- **Weather:** reads Noctalia's existing weather cache, location and temperature-unit preference. Cache age is shown; stale or missing conditions are not presented as current. Open Weather for native configuration and details. The dashboard does not send a second location request to a weather provider.
- **Connections:** local Wi-Fi, Ethernet and Bluetooth status, with native network/Bluetooth controls. Polling never scans, pairs devices, changes radios or joins a network.
- **Clipboard:** hidden by default. Reveal reads only the current text clipboard, previews up to 400 characters locally, and hides it again after 30 seconds or when the dashboard closes. History opens Noctalia's native clipboard panel. Clipboard contents never enter the assistant's state, conversation archive or AI requests.
- **Screen capture:** explicit buttons for region/fullscreen screenshots, starting a region recording, stopping recording and native recorder settings. Screenshots use Noctalia's configured destination/options; recording uses the official `noctalia/screen_recorder` plugin. Nothing is captured automatically or uploaded to an AI provider.
- **World radio:** a rotating globe with a decorative cloud of orbiting satellites, paged station choices, playback controls and volume. Hover to pause rotation and see the country name, then click the country itself to fetch stations from [Radio Browser](https://docs.radio-browser.info/). The arrows rotate the globe; Pause/Rotate controls automatic motion. The country-name button opens a fixed, paged picker with alphabet groups and 250 countries/territories, including small islands that are difficult to click. Explicitly choose a station to play through the installed `mpv`; clicking a different station switches directly without Stop, preserving volume. Rapid clicks keep the latest selection. Country selection never starts audio, and ocean clicks select nothing. There is no autoplay, automatic resume, radio account or AI request from the globe itself. The satellites are decorative, not live orbital tracking. Streams depend on station availability and regional restrictions, and some countries have no listed stations. Globe borders and click regions share offline [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/) geography; source details and regeneration instructions are in `assets/globe/README.md`.
- **JARVIS USAGE:** requests, successful/failed requests and provider-reported tokens/cost for this widget. Tracking begins when usage recording is enabled; these are not account-wide totals or quota percentages. Missing token/cost reports show a dash. Reported cost is not a billing statement.
- **Live notifications:** the actual currently active Noctalia notifications, read through its public D-Bus service. **Open history** explicitly opens the native notification center for older notifications. Polling never marks, dismisses or invokes notifications. Disable **Notification text previews** to show application names without message titles/bodies. Notification content is not saved by the widget or sent to any AI provider.
- **Voice controls:** listening state, Talk/Cancel, Settings, Wake and Voice. Pending system actions show **Review action**, which opens the full details before approval; the desktop cannot approve them directly. These controls remain behind applications; click the foreground reactor when they are covered.

Chat/conversation and AI-account cards are not displayed on the desktop. Click the reactor to open Chat and its local conversation archive, or use Settings to manage accounts. Chat shows up to the latest 50 messages; opening a saved conversation restores its provider/model without sending a model request.

The dashboard uses a click-through backplate and separate bottom-layer surfaces for navigation, greeting, side panels and operations. Explicit top/left anchors keep the panels beside the reactor rather than overlapping it. No surrounding panel rises with the reactor or intercepts its central click target. Only an explicit click opens Chat, history or settings above apps.

The dashboard groups its compact cards into two side columns, leaving only the greeting and reactor in the center. Usage and clipboard sit beneath the left-side monitor and notifications; weather, connections, capture, voice controls and the globe occupy the right side. There is no bottom strip or floating globe beside the reactor. Desktop cards are fixed-size and do not scroll. Notifications show a bounded recent subset with a History button; station lists use pages, and clipboard previews use a few lines. This preserves useful controls without allowing long content to stretch a surface offscreen.

Radio playback continues when you cover or hide the desktop, until you click Stop. To avoid a broadcast saying “Hey Jarvis” and activating the assistant, background wake listening pauses while JARVIS Radio is active and resumes shortly after it stops. The Wake preference is unchanged; manual Talk remains available. Radio directory requests and streams contact public third-party servers, which receive normal network metadata such as your IP address. The dashboard does not send station names or stream data to an AI provider; explicitly asking Codex to control radio can include station-list text in its tool results. The player uses its own private local socket, isolated configuration and audio-only fixed arguments; stopping it never kills unrelated media players.

## Voice and personalization settings

Open **JARVIS Settings → Voice & personalization** (or run `jarvis settings`).

- **What should JARVIS call you?** Enter a name or preferred form of address and click **Apply**, or press Enter. It updates the desktop greeting and instructions for subsequent AI replies with every provider, including Codex system access. Names support Unicode and punctuation, up to 60 characters. Leave it blank and apply to remove the preference; JARVIS is then instructed not to assume a name or honorific. Changing it does not rewrite saved conversations or interrupt an answer already in progress. The saved name is included in future requests to the selected AI provider; unsaved drafts stay local.
- **Voice activation sensitivity** ranges from 0–100 and saves when you release the slider or finish a keyboard adjustment. **50** preserves the original level, **75** gives up to 2× local input gain, and **100** up to 4×; lower settings attenuate the input. Loud chunks are peak-limited to avoid clipping. Above **50**, the slider also lowers the acoustic candidate threshold from **0.75** toward **0.50**, only in the independently transcribed prefix path. That acoustic route still requires two consecutive matching frames and a leading “Hey Jarvis” address. A separate exact-text route can recover a missed acoustic candidate, but requires agreement between both local speech recognizers. The observed “Hey Javas” transcription needs additional strong acoustic confirmation, described below; increasing sensitivity never weakens that check. **Reset to 50** restores the original gain and threshold. Higher values also boost background noise and may increase false activations; model scores are not calibrated confidence percentages. Sensitivity cannot fix the wrong microphone selection or guarantee detection in noise.

Sensitivity affects only JARVIS's background wake capture and the prompt captured with it, including both local wake detectors and second-pass transcription. It does not change system microphone volume, manual Talk capture, or the separate spoken-stop detector. The exact **Hey Jarvis** phrase, confidence/timing checks and second-pass confirmation remain intact. Changes reopen an idle wake capture automatically; an already-started prompt or AI task is allowed to finish. No backend restart is needed after changing either setting. Both preferences survive restarts and provider changes.

CLI equivalents: `jarvis set-wake-sensitivity 75`, `jarvis set-preferred-name "Captain"`, and `jarvis set-preferred-name ""` to clear the name. The slider uses Noctalia's native value-driven control and release callback ([official UI definitions](https://github.com/noctalia-dev/official-plugins/blob/main/noctalia.d.luau)).

## AI accounts

Click the icon, then the **gear** in Chat to open J.A.R.V.I.S settings. The **AI provider** dropdown selects **OpenAI (ChatGPT/Codex)**, **Google (Gemini)**, or **Anthropic (Claude)**. Each account card shows whether its official client is installed and signed in.

Choose **Sign in** on the account card to open its official login in a terminal and browser. Finish there, return to settings, and choose **Refresh accounts**. The widget does not ask for passwords. Changing the provider starts a new conversation, so the previous provider's transcript is not sent to the newly selected provider. Speech recognition and spoken replies stay local.

For Google, choose **Sign in with Google** in the Gemini terminal. Use `/auth` to change accounts and `/quit` when finished. A **Configured** badge means Google login was detected but has not been verified with a model request.

The **Model** section offers provider-specific presets and a custom model-ID field with **Apply**. Select **Provider default**, or apply an empty field, to let the official client choose. Each provider remembers its own model preference. Model availability and usage limits depend on your account.

Each provider's CLI account/plan eligibility applies; access to a chat website does not necessarily include CLI access. The isolated CLI installation and pinned versions are documented in `~/.local/share/noctalia-jarvis/AI-CLI.md`.

## Desktop actions

Supported controls: volume, brightness, media playback, targeted Spotify/YouTube Music controls, mute, Do Not Disturb, scheduled night light, light/dark theme, common installed apps, standard home folders, websites, web searches, and copying text.

With **Codex system access** off, actions use validated fixed arguments; this mode cannot run arbitrary shell instructions or delete files. Its web-search action opens results in a browser rather than browsing inside the model.

### Codex system access

The **Codex system access** toggle in JARVIS settings enables an agentic desktop assistant for the OpenAI provider using the existing Codex sign-in. It can combine shell/file tools, live web search and native desktop helpers in one request: inspect relevant state, perform the requested steps, and verify the result instead of merely returning instructions. Google and Claude retain their limited, tool-disabled planner. Disabling system access cancels the current task immediately. The preference survives restarts.

This uses the [Codex app-server integration](https://learn.chatgpt.com/docs/app-server), not an imitation shell-command planner. It does **not** automatically inherit every tool from this ChatGPT/Codex conversation: browser/computer automation, image generation, account connectors, plugins and MCP servers are not imported. They require separate supported integrations and authorization; some [plugins are desktop-only](https://learn.chatgpt.com/docs/plugins). JARVIS must report unavailable capabilities rather than pretend it used them.

Live web search is available for current information and public lookups, including song discovery; it is no longer gated by music-related keywords. The agent should search only when relevant, cite its sources, and keep queries minimal. Local files, clipboard contents and messages must not become search queries without an explicit request to disclose them. Search does not open a browser window.

Choose the approval mode in **Settings → Codex system access**:

- **Ask before changes** (default): a read-only command sandbox with command network access disabled. Harmless sandboxed reads may run automatically; writes, command network operations and commands needing escalation require single-use approval. Native web search remains available for relevant public lookups, so this is not an offline mode. Enable with `jarvis set-system-access approve`.
- **Ask only for administrator commands**: full access as your normal desktop user, without a filesystem or network sandbox. Requested file changes, deletions, downloads, radio, captures, calendars and other ordinary commands can run without extra prompts. This is **not root access**. Direct administrator commands (`sudo`, `sudoedit`, `su`, `doas`, `pkexec`, `run0`, including common absolute paths) are covered by prompt rules, even when authentication is cached. Enable with `jarvis set-system-access sudo`. Outgoing email/messages retain their separate exact-content review.

Both modes keep **on-request approval and the human reviewer**; changing the mode is allowed only while idle. Disabling system access cancels the active task and remembers the selected mode. Click the reactor or **Review action**, inspect the complete command/working directory or file diff, then **Approve** or **Reject**. Full details are scrollable inside the separate Chat review dialog; the compact desktop dashboard does not scroll. Rejection, cancellation, timeout, switching tasks and disabling the feature invalidate pending approval. The adapter never accepts a requested session-wide grant, rule amendment or automatic reviewer.

Administrator authentication must happen in a trusted native terminal or system authentication dialog, never in JARVIS chat. Approval alone does not provide a password or bypass operating-system permissions. No sudoers, polkit or password settings are changed. Review commands carefully: an approved command may have broad effects. Unsupported approval requests and incomplete or oversized review details fail closed.

**Full-access limitation:** command-prefix rules are not an operating-system privilege boundary. They cover recognized direct commands and shell forms supported by Codex, not every possible script, interpreter, wrapper or indirect privileged service. JARVIS is instructed to invoke elevation directly and separately and never evade review; arbitrary code with your user access is still powerful. Use **Ask before changes** when you need sandbox isolation, rather than treating the administrator-only mode as a security guarantee. See [Codex rules and shell matching](https://learn.chatgpt.com/docs/agent-configuration/rules).

Each system request starts a fresh isolated Codex home, excluding inherited user rules, project instructions, plugins, hooks, MCP servers and other tool integrations. Administrator-only mode installs JARVIS's own fixed prompt rules in that private home. Only a symlink to the existing Codex authentication file is reused; credentials are not printed or placed in conversation history. Temporary request data is private and removed afterward. This configuration isolation does not sandbox full-access commands. If Codex unexpectedly replaces the authentication link, the private directory is retained and an error requests sign-in review instead of copying credentials back over the user's account.

### Voice system commands

With **OpenAI + Codex system access** enabled, JARVIS knows the native desktop, weather, music, radio, capture, calendar, messaging and scheduling helpers. Requests follow the selected approval mode; administrator commands and message sending still require review. Examples:

- “Hey Jarvis, set the volume to thirty percent and turn on Do Not Disturb.” Controls also cover brightness, mute, Wi-Fi, Bluetooth, scheduled night light, theme and existing power profiles. Definite states use set/enable/disable, not unreliable toggles. Supported settings are read back; an accepted request without matching observed state is not reported as verified.
- “Hey Jarvis, what is the weather?” Reads the existing Noctalia weather cache with its location, units and age. Stale data is labelled; current-information requests can use relevant location and web tools. No background tracking is added.
- “Hey Jarvis, read my clipboard” or “copy this text to my clipboard.” Clipboard content is read only on request, never as part of desktop status, and is treated as untrusted data. Requesting its use includes that text in the AI tool result. It is limited to 8,192 characters; contents are not automatically executed or searched online.
- “Hey Jarvis, show me radio stations in Japan,” then “Hey Jarvis, play that station.” Choosing another station switches directly. While radio is playing, click **Talk** for voice commands because background wake detection is paused.
- “Hey Jarvis, take a screenshot.” This saves the focused display locally without copying it to the clipboard or sending it to AI. A region request opens the native picker; cancellation or an unfinished picker is not reported as a saved image.
- “Hey Jarvis, record my screen for ten seconds.” This creates a **silent local recording of the first display**, not live sharing. The default is 10 seconds; supported duration is 5–60 seconds. Only this helper's recording is stopped, with a three-second finalization grace. Files are private under `~/Pictures/JARVIS/` and `~/Videos/JARVIS/`. Region recording requires `slurp`; without it, JARVIS reports the missing dependency rather than recording the whole screen.
- “Hey Jarvis, inspect what is using my CPU” or “Hey Jarvis, move this file to my Documents folder.” Relevant reads may run automatically. Writes require review in **Ask before changes** mode; administrator commands require review in both modes. Performance changes should be small, reversible and measured, not blanket tuning or disabled protections.
- “Hey Jarvis, set a ten-minute timer for the laundry,” “Hey Jarvis, set an alarm tomorrow at eight AM,” or “Hey Jarvis, cancel my laundry timer.” Ambiguous times or multiple matching jobs require clarification.

Alarms and timers use private per-job metadata and persistent, narrowly named user systemd units, not a long-running AI request. They survive JARVIS restarts. They deliver **desktop notifications using your normal notification sound/DND settings**, not a continuous ringing alarm or forced audio. They do not wake a sleeping or powered-off computer; missed jobs can notify when the user session resumes. A successful helper response confirms that the timer unit was activated. No test alarms are created during installation.

For direct local use: `jarvis desktop status`, `jarvis desktop status volume`, `jarvis desktop apps`, `jarvis desktop weather`, or `jarvis desktop set dnd on`. These commands return JSON. Status reads settings only, not clipboard contents, notifications, messages, location or screenshots. Power-profile changes use the existing desktop service; they do not overclock hardware or disable protections.

### Local Spotify and YouTube Music

JARVIS controls the installed **Spotify** and **YouTube Music Desktop App (YTMDesktop)** through their local MPRIS interfaces. It reuses the apps' existing sign-ins, without additional OAuth applications, API keys, browser automation or a network companion server. It never uses global media keys for these commands, so an unrelated browser video is not selected accidentally. No music is downloaded or copied by this helper.

Examples with OpenAI system access enabled:

- “Hey Jarvis, play music on Spotify.” Opens Spotify if needed and resumes its selected music.
- “Hey Jarvis, pause YouTube Music.” Also supports resume/play, next, previous and stop for the named app.
- “Hey Jarvis, set YouTube Music volume to thirty percent.” Changes the player's own volume, not desktop volume.
- “Hey Jarvis, what is playing on Spotify?” Reads current track metadata on demand.
- “Play this track in YouTube Music: [watch link].” Spotify track/album/playlist/artist links and native URIs are also supported.
- “Hey Jarvis, play Paint It Blue from Ace Combat eight on YouTube Music.” The agent searches public results for the title, artist and version, then opens the verified watch link in the requested local app in the same task.

**Search and verification:** song-name lookup uses native Codex web search with OpenAI system access enabled, not a new music API account. It uses public music terms only, checks the recording/version, and asks about genuine ambiguity instead of inventing a track ID. Other providers and the limited planner do not gain song-name lookup. The local open helper waits for the exact requested track ID **and** Playing state. If that exact track is selected but paused, it issues Play once; it never resumes a mismatched old queue. Matching titles alone are not identity. Check `confirmed`, `matched_track` and `requested_track_id`; a collection link cannot confirm a particular track.

YTMDesktop encodes underscores and hyphens in its MPRIS track paths as `_5f` and `_2d`. The helper decodes those canonical [D-Bus object-path escapes](https://gnome.pages.gitlab.gnome.org/gtk/gio/func.dbus_escape_object_path_bytestring.html) exactly once before comparing the video ID, including when the player provides no URL. Raw or malformed paths are not treated as verified identities, and conflicting URL/path IDs still fail verification. This prevents an already-selected song such as “Gaffed Card” from being mistaken for the old queue and left paused.

**Limits:** a public search may miss a song or find only an unofficial upload; uncertain results require clarification or a supplied link. YouTube links need a video ID, optionally with a playlist ID; playlist-only links are not supported. Apps must be signed in and able to play the requested content. In YTMDesktop 2.1, enable **Settings → Integrations → Enhanced media service** if its player is not available. A command being accepted or an app opening is not proof that music started. See the [MPRIS specification](https://specifications.freedesktop.org/mpris/latest/Player_Interface.html), [YTMDesktop media-service release notes](https://github.com/ytmdesktop/ytmdesktop/releases/tag/v2.1.0), and [YTMDesktop native play links](https://github.com/ytmdesktop/ytmdesktop/wiki/URI).

An unspecified music target chooses the only running music player, or the sole playing player when both apps are open. Otherwise JARVIS asks which app instead of guessing. It does not pause another app or stop JARVIS Radio unless requested. Only explicit play/launch/link requests can open an app; pause, next, previous, stop and volume never launch one. “Jarvis stop” while JARVIS speaks still interrupts JARVIS's own voice; say “pause Spotify” or “stop music” to control music. Playback remains owned by the music app, not the JARVIS backend, and continues across JARVIS restarts.

The helper uses `busctl` and `gio`, returns bounded JSON, and contacts only the local session bus/application launcher. The music clients themselves still contact their streaming services. Track metadata from an explicit system task can be included in the AI's tool results; no background music polling or listening history is added. With system access off, the bounded planner supports `music` actions such as `spotify:play`, `youtube-music:pause` or `auto:next`, with the existing action-review flow; richer metadata, links and per-player volume use the system helper.

CLI equivalents:

```sh
jarvis music status
jarvis music play spotify
jarvis music pause youtube-music
jarvis music next spotify
jarvis music volume youtube-music 30
jarvis music open youtube-music 'https://music.youtube.com/watch?v=VIDEO_ID'
```

### Local and CalDAV calendars

The **J.A.R.V.I.S Local** calendar is registered with Noctalia through `~/.config/noctalia/jarvis-calendar.toml`. Its private vdir collection is `~/.local/share/noctalia-jarvis/calendar/jarvis-local/`. Noctalia watches local events and delivers their reminders using its existing calendar service.

For example: “Hey Jarvis, add a local calendar event tomorrow from two to three PM called Project review, and remind me fifteen minutes before.” Or: “Hey Jarvis, add a reminder to my local calendar tomorrow at nine AM to call the dentist.” Calendar reminders are represented as one-minute events with a reminder at the start, not task-list items. JARVIS asks for an unclear calendar, date, start time or event duration before writing.

Configured **CalDAV** accounts use Noctalia's existing account settings and sanctioned Secret Service/password-file credentials; never paste a password into chat. Manage connections in **Noctalia Settings → Calendar**. The helper discovers calendars before writing, uses timezone-aware timestamps, and can create events with optional description, location and `VALARM` reminders. Native ICS subscriptions remain read-only. Invitations, recurring events, event editing/deletion and task lists are not implemented by this helper. A failed remote write is not silently replaced with a local event, and an uncertain write must be checked before retrying to avoid duplicates.

Calendar notifications depend on **Calendar → Reminders** being enabled and follow DND. Omitting a per-event reminder uses Noctalia's default reminder policy, not guaranteed silence. Cloud events appear after Noctalia syncs; local vdir changes are watched. Event details you explicitly ask Codex to schedule are included in its request/tool results and sent to the selected CalDAV server when using a cloud calendar. Credentials and the encrypted Noctalia event cache are not returned by the helper.

## Connection and privacy

### Messaging accounts

**Settings → Messaging accounts → Open messaging**, the envelope in Chat, or `jarvis messaging` opens the separate multi-account composer. Gmail and Outlook use official OAuth sending permissions; work/school Teams uses existing chats; Beeper provides the supported connected chat networks. These accounts are independent of AI-provider sign-in and require explicit setup. See [Messaging setup](MESSAGING_SETUP.md) for Google/Microsoft app registration, Beeper configuration, supported scope and privacy details.

Every send requires a full exact-content review and a single-use **Approve and send** click. No account is connected and no test message is sent automatically. One recipient/chat and plain text only; no attachments, CC/BCC, bulk sending, inbox management, Teams channel posts or automatic replies. Chat discovery is explicit and bounded. Cancellation prevents an unsent draft but cannot recall an already submitted message; uncertain results must be checked in the destination app before trying again. Settings drafts do not go to AI; voice/AI message composition uses the normal provider conversation.

The selected provider's official CLI owns its credentials and receives the recognized request plus up to 12 recent conversation messages. The widget does not retain passwords. With system access off, OpenAI uses a read-only, ephemeral Codex run with shell tools, connected apps, and web search disabled. With system access on, Codex can inspect local information relevant to the request and run commands under the selected approval mode; tool results may therefore be sent to OpenAI. Administrator-only mode also permits normal-user filesystem and network activity without extra prompts. Claude and Gemini run with tools, hooks, extensions, and MCP connections disabled. Each provider's account and CLI usage limits apply. Switching providers starts a new conversation and retains the previous one in the local archive; model preferences are saved separately for each provider. ChatGPT Dots is not exposed as a native backend: no supported public Dots messaging API was found in the official documentation, and no browser handoff or private-endpoint integration is installed. Dots can separately [delegate to Codex on a connected computer](https://developers.openai.com/training/walkthroughs/dots/work-and-codex); that is not a native JARVIS conversation connection.

Wake detection, microphone audio processing, and speech synthesis stay on this computer. Streaming wake detection does not wait for sentence-ending silence. Two consecutive recent openWakeWord frames meeting the sensitivity-dependent threshold open a candidate: **0.75** at sensitivity 0–50, decreasing linearly to **0.50** at 100. An independent local transcription must then confirm the leading “Hey Jarvis” address before showing the listening animation. The one observed spelling “Hey Javas” is also accepted, but only with two consecutive acoustic frames scoring at least **0.90**, verified within the first 320 milliseconds of that same continuous candidate event. Later unrelated hits cannot supply that proof. Corrected spelling has separate capture-specific evidence and is never labelled an exact transcription. Bare names, other greetings, other name spellings and embedded mentions remain rejected.

If the acoustic model misses the phrase, an alternative candidate can begin when full-vocabulary Vosk reports the exact leading “hey jarvis” in at least three audio-spaced observations spanning 300 milliseconds. Independent local prefix transcription must also hear the exact leading “Hey Jarvis”; tentative text alone never activates it. This route carries distinct, non-acoustic evidence and cannot authorize “Javas” or greeting substitutions, even in the final request transcription. Corrections cancel a tentative text candidate, its origin stays fixed, and retries are bounded rather than repeatedly accepting an old partial result.

The direct path without independent prefix transcription keeps its fixed **0.75** threshold and does not accept name corrections. Incorrect or missing tentative Vosk words no longer veto independent confirmation. Tentative text and acoustic hits alone cannot activate it. Verification starts after 200 milliseconds of additional audio and can retry every 400 milliseconds, at most three times within 1.5 seconds of that acoustic event. Further hits cannot extend the same candidate; a new candidate requires at least 400 milliseconds of acoustic quiet followed by a fresh match. The complete recording is transcribed and its address checked again before any AI request or action. Only capture-specific evidence from the acoustic route of the independently confirmed exact prefix or strongly corroborated spelling correction permits “Hey Javas” in this second transcription. Bare commands remain rejected. Streaming evidence has no invented word-confidence values and cannot enable greeting aliases.

The finalized fallback still requires the two-word address at the start of recognition, with both word confidences at least 0.80. A time-correlated acoustic match can recover a literal “hey” at confidence 0.50 paired with “jarvis” at 0.80, or the spelling “a” at 0.80 paired with “jarvis” at 0.90. Only finalized evidence with name confidence at least 0.90 and matching acoustics permits the second transcription's “a Jarvis” spelling. Consecutive finalized “Hey” and “Jarvis” results can join across a pause of up to 1.2 seconds; intervening words cancel that match and a standalone “a” is never carried forward. Missing acoustic models or verifier failures disable the acoustic route, not exact-text confirmation or the stricter finalized fallback. Decoder and acoustic scores are not calibrated probabilities.

All capture paths retain the wake phrase and the beginning of an immediately following request in a bounded 35-second buffer. Streaming capture retains a three-second look-back from the recognition segment's first partial words, or from the acoustic event if partial words are absent; that origin stays fixed through retries and decoder boundaries. A pending finalized “Hey” is also retained. Capture does not cut at the later detection time. The same microphone stays open through local prefix verification and command capture, including audio queued while verification runs. If you pause after the address, it waits up to five seconds for your request. When prefix verification hears only the address, a 250-millisecond speech-start guard avoids treating its trailing sound as a command; audio during the guard is still retained. Trailing silence is measured from captured audio rather than decoder delays. A wake-only timeout or Finish returns to idle without opening a second recorder. Readiness is reported only after microphone audio arrives, and failed confirmation is silently discarded. Wake listening pauses during an answer, action approval, or speech playback, and briefly afterward to avoid self-triggering. Temporary prefix and request recordings are private and deleted after processing; prefix recognition is never sent to AI. Confirmed voice requests and typed requests are sent as text to the selected provider. This is not speaker identification: another person or recording saying the wake phrase may still activate it, and recognition errors remain possible.

If a decoder partial becomes older than the retained audio, the listener renews stale recognition context only after at least 1.5 seconds of conservatively measured raw-input quiet, with no live candidate. The same recorder stays open. It never clips an active sentence to manufacture a leading wake phrase, and amplified input cannot redefine that quiet boundary. The native widget reads successful state changes from the status file alone, so a delayed command response cannot hide a newer listening or transcription state.

Command completion also considers low-level background noise inside the retained prefix, including when its origin is zero and there is no separate preceding-background slice. This estimate uses only the latest five seconds of raw 20-millisecond levels, requires at least half a second of low-level evidence and multiple contrasting frames, and is frozen when the wake is accepted. It does not increase during the request or change system microphone settings. Offline synthetic tests cover noisy endpoints and softer following commands; speech close to the noise floor can still be misrecognized or truncated, so these checks do not establish actual microphone accuracy.

The optional verifier uses three pinned ONNX models in `~/.local/share/noctalia-jarvis/models/openwakeword/`, existing NumPy/ONNX Runtime, and local CPU inference. No microphone audio is uploaded to obtain or run these models. Model source, checksums, attribution and licenses are recorded alongside those assets; pretrained openWakeWord models have noncommercial CC BY-NC-SA 4.0 terms. No cloud wake-word service or additional account is involved.

Conversations and usage are stored owner-only in `~/.local/state/noctalia-jarvis/memory/state.json`, with up to 50 conversations and 100 messages per conversation. Chat displays the latest 50 messages; only the latest 12 are used as model context. The upgrade imports the remaining legacy conversation, not older messages that were already discarded. The latest conversation and status are also stored owner-only in `~/.local/state/noctalia-jarvis/status.json`. Clear the current conversation with the trash button or `jarvis clear`; this does not erase other archived conversations. The private Unix socket lives under `$XDG_RUNTIME_DIR/noctalia-jarvis/`; there is no network listener. Model attribution and pinned dependencies are in `~/.local/share/noctalia-jarvis/MODELS.md` and `requirements.txt`.

## Commands

```sh
jarvis show
jarvis hide
jarvis chat
jarvis settings
jarvis accounts
jarvis restart
jarvis reload
jarvis runtime-status
jarvis location
jarvis location diagnose
jarvis set-provider openai
jarvis set-model gpt-6.3-astra
jarvis set-model ""
jarvis set-system-access approve
jarvis set-system-access off
jarvis login google
jarvis ask "Explain why the sky is blue"
jarvis listen
jarvis stop
jarvis cancel
jarvis toggle-wake
jarvis toggle-voice
jarvis clear
jarvis new-chat
jarvis open-conversation CONVERSATION_ID
jarvis status
```

For a compositor keybind, use `jarvis listen` or `jarvis chat`.

## Location

With OpenAI/Codex system access enabled, JARVIS can look up location when it is relevant to your request, such as local weather or nearby places. Say **“Hey Jarvis, what location are you using?”** or run `jarvis location`. It first tries an available, authorized GeoClue system service at city-level accuracy, then falls back to Noctalia's existing cached weather location. Missing system services or denied permissions are not bypassed, and no service is installed automatically.

The fallback is explicitly labeled **cached desktop weather location**, not current GPS position. It may come from your configured address, manual coordinates or Noctalia's previous automatic lookup. The helper never makes a new public-IP lookup or refreshes weather. It reports the source, age and stale status; a weather fetch timestamp does not establish when the PC was located. Coordinates are rounded to 0.01 degrees, with original-source accuracy reported separately when known.

Location is not attached to every AI request, tracked continuously, or stored as a separate location history. When requested through Codex, returned location information enters that request's tool context and may be retained in its conversation. Normal tool approvals still apply. `jarvis location diagnose` checks fallback availability without contacting GeoClue or printing place names or coordinates. Native Noctalia location and GeoClue permission settings remain unchanged.

## Maintenance

Open **JARVIS Settings → Maintenance** for **Restart JARVIS** (voice/AI backend) and **Reload widget** (only JARVIS's native UI module). Neither resets accounts, preferences or saved conversations, and neither restarts the desktop session. Restarting while a task is active requires an explicit interruption confirmation; it cancels that task. The CLI equivalents are `jarvis restart` and `jarvis reload`, with `jarvis runtime-status` for a read-only check.

An explicitly approved voice self-restart uses a fixed three-second deferred user-service restart so it can survive the current assistant process ending. JARVIS reports it as queued, not already complete. It is never used automatically to get around an error or a denied action. Local alarms/timers and independent radio playback are not reset by restarting the voice backend.

The backend starts with your graphical session as `noctalia-jarvis.service`. Configuration lives in `~/.config/noctalia-jarvis/config.json`; restart the backend after editing it. Voice and wake toggles, wake sensitivity, preferred name, system-access approval mode, the selected provider, and per-provider model preferences are saved separately in `~/.local/state/noctalia-jarvis/preferences.json`.

Voice selection lives in `~/.config/noctalia-jarvis/voice.json`. The default is `bm_george` at speed `1.03`; other British male options include `bm_fable` and `bm_lewis`. Restart the backend after changing the voice. All synthesis runs locally, with four CPU threads and no additional API account.

Full request transcription uses [faster-whisper](https://github.com/SYSTRAN/faster-whisper) with Whisper `small.en`, local CPU int8 inference and six threads. The model loads once on demand, without GPU memory or cloud audio. Beam search, local voice-activity filtering and uncertainty checks replace the small Vosk request decoder; Vosk remains the always-on wake/stop recognizer. Transcription uses no prior conversation, invented correction prompt or song-specific word bias. Uncertain decoded segments reject the entire request instead of executing a partial command. Names and background noise can still cause errors; the second-pass “Hey Jarvis” check remains in place.

Model assets are under `~/.local/share/noctalia-jarvis/models/faster-whisper-small.en/`; their pinned source revision and checksums are recorded in `MODELS.md` beside the speech environment. Missing Whisper assets/packages retain the original Vosk fallback and report that in diagnostics; inference errors do not silently switch decoders. Dependencies are pinned in the existing speech `requirements.txt`, including `av==16.1.0`: PyAV 19 removed a decoding argument still used by faster-whisper 1.2.1. A local synthetic speech test and silence test pass; these are not a substitute for testing your actual microphone.

```sh
systemctl --user restart noctalia-jarvis.service
systemctl --user status noctalia-jarvis.service
journalctl --user -u noctalia-jarvis.service -n 40
codex login status
codex login
~/.local/share/noctalia-jarvis/venv/bin/python ~/.local/share/noctalia/plugins/jarvis/backend.py diagnose
noctalia plugins lint ~/.local/share/noctalia/plugins/jarvis
~/.local/share/noctalia-jarvis/venv/bin/python -m unittest discover -s ~/.local/share/noctalia/plugins/jarvis -p 'test_*.py'
lua ~/.local/share/noctalia/plugins/jarvis/test_layout.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_ui.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_settings.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_monitor.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_desktop_data.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_dashboard.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_panel.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_radio_ui.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_globe.lua
lua ~/.local/share/noctalia/plugins/jarvis/test_reactor.lua
```

If the microphone is unavailable, choose the correct default input in Noctalia's Audio settings, then toggle Wake off/on. English recognition works best with a reasonably clear microphone signal. Click Talk or use Chat if a name or unusual phrase is not recognized correctly.

To stop everything:

```sh
python3 ~/.local/share/noctalia/plugins/jarvis/radio.py stop
noctalia msg plugins disable eugene/jarvis
systemctl --user disable --now noctalia-jarvis.service
```

The pre-widget Noctalia settings backup is in `~/.config/noctalia/backups/before-jarvis-20261219-211917.toml`. Existing desktop widgets were preserved.

Implementation references: [official Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode), and the installed Noctalia plugin API documentation under `/etc/xdg/quickshell/noctalia-shell/docs/user/plugins/development/`.

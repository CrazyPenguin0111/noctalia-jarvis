# Messaging account setup

Open **JARVIS Settings → Messaging accounts → Open messaging**, the envelope in Chat, or `jarvis messaging`. Messaging accounts are separate from the AI provider sign-in. No accounts are connected automatically and setup never sends a test message.

## What is implemented

- Multiple Gmail and Outlook sending accounts; select the exact sender and supply one full recipient email address.
- Existing work/school Teams chats, using delegated Microsoft Graph permissions. Personal Teams Free, new chats and Teams channel posts are not included.
- Connected Beeper accounts, including its supported WhatsApp, Messenger and Discord connections. JARVIS selects an individual, writable, unmerged chat so a merged conversation cannot silently route through another account.
- One plain-text message at a time. No attachments, CC/BCC, bulk sending, inbox management, or automatic replies.
- A separate scrollable review shows the full account, destination, subject and exact body. **Approve and send** is single-use. Cancellation invalidates unsent drafts; it cannot recall an already submitted message.

## Gmail

JARVIS needs your own Google OAuth client; it does not reuse browser cookies, ChatGPT connectors, Thunderbird credentials or another application's registration.

1. In [Google Cloud Console](https://console.cloud.google.com/), choose or create a project, enable the **Gmail API**, and configure Google Auth Platform branding/audience/data access. If the app is in Testing, add your own Gmail addresses as test users.
2. Create an OAuth client with application type **Desktop app**, then download its JSON file. Make that file owner-only, for example `chmod 600 ~/Downloads/client_secret_example.json` using its actual name.
3. In JARVIS Messaging choose **Connect Gmail**. The private setup terminal asks for the client file path once, then opens Google's sign-in/consent page. Select the intended account.
4. Repeat Connect Gmail for other Gmail accounts, then **Refresh** in Messaging. Reconnecting the same verified identity updates its credentials without duplicating its saved account ID.

Scopes: `openid`, `https://www.googleapis.com/auth/userinfo.email`, and `https://www.googleapis.com/auth/gmail.send`. No mailbox-reading permission is requested. Google handles passwords/MFA. The localhost callback exists only during sign-in and expires after three minutes. Testing-mode refresh tokens involving Gmail scopes can expire after seven days; reconnect as needed or complete the appropriate publishing configuration.

Official references: [Desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app), [Gmail sending](https://developers.google.com/workspace/gmail/api/guides/sending), [token expiration](https://developers.google.com/identity/protocols/oauth2#expiration).

## Outlook and work/school Teams

1. In [Microsoft Entra app registrations](https://entra.microsoft.com/), register a public desktop application. To use both personal Outlook and work/school accounts, choose the supported account type covering organizational directories and personal Microsoft accounts. Your organization may instead require its own approved single-tenant app; this helper currently uses Microsoft's common/organizations authorities.
2. Add the **Mobile and desktop applications** platform with redirect URI `http://localhost`. Do not create or paste a client secret: this is a public-client flow.
3. Configure delegated Microsoft Graph permissions: **User.Read + Mail.Send** for Outlook; **User.Read + Chat.ReadBasic + ChatMessage.Send** for Teams. JARVIS requests only the permissions for the chosen connector. An administrator may need to approve the application or scopes; the integration cannot bypass tenant policy.
4. Choose **Connect Outlook** or **Connect Teams** in Messaging. Enter the Application (client) ID when asked by the setup terminal, then sign in with Microsoft in your browser. Repeat for each account. Outlook and Teams remain separate choices even when they use the same Microsoft identity.
5. Refresh accounts. For Teams, select the account and explicitly **Load chats** or search. The initial implementation searches the first 50 existing chats, not the complete organizational directory; Graph can limit expanded participant metadata. If a chat is not shown, do not guess its ID or substitute another chat.

No Outlook mailbox-reading scope is requested. Teams reads chat metadata for exact destination selection, not message history. Microsoft accepting an Outlook send does not establish recipient delivery.

Official references: [Desktop app registration](https://learn.microsoft.com/en-us/entra/identity-platform/scenario-desktop-app-registration), [Outlook sendMail](https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0), [Teams chat listing](https://learn.microsoft.com/en-us/graph/api/chat-list?view=graph-rest-1.0), [Teams message sending](https://learn.microsoft.com/en-us/graph/api/chat-post-messages?view=graph-rest-1.0).

## Beeper

1. Beeper Desktop 4.3.446 is installed for this user at `~/.local/opt/beeper/Beeper-4.3.446-x86_64.AppImage`, with `beeper` and an application-menu launcher. It was downloaded from Beeper's official Linux download endpoint. This is a standalone user install, not a system package or an automatic update service.
2. Open Beeper, sign in or create your account, and connect your desired chat networks in Beeper. You must perform sign-in, MFA and account-selection steps yourself. Do not give JARVIS recovery keys or passwords.
3. Enable the Desktop API in Beeper **Settings → Developers**, and create an access token under its approved connections. Beeper must stay running; the API is local to this computer.
4. Choose **Connect Beeper** in JARVIS Messaging and paste the token into the private terminal prompt, never chat. This imports public metadata for the currently connected Beeper accounts. After adding more networks in Beeper, connect again to import them, then Refresh.
5. Select the intended network/account and explicitly load/search chats. No message is sent until a separate JARVIS review is approved.

JARVIS uses only `127.0.0.1:23373` for this connector; it does not expose a relay on your network. Beeper's own network connections can use its cloud (including Discord) or on-device operation, depending on the network and configuration. Beeper is a third party, not an exemption from network terms or automation restrictions. Multi-account limits and subscription requirements depend on its current plan. There is no bulk automation here. Incidental chat-preview fields returned with metadata are discarded, not displayed to the model or stored as message history.

Official references: [Beeper Desktop API](https://developers.beeper.com/desktop-api/), [authentication](https://developers.beeper.com/desktop-api/authentication/), [connection privacy](https://help.beeper.com/en_US/troubleshooting/beeper-on-device-vs-beeper-cloud-what-goes-to-beeper-servers).

## Using voice and reviewing delivery

With OpenAI **Codex system access** enabled, examples after connecting accounts:

- “Hey Jarvis, email person@example.com from my personal Gmail account, subject Running late, saying I will be there at six.”
- “Hey Jarvis, find my Teams chat with Alex and prepare a message saying the report is ready.”
- “Hey Jarvis, message Alex on WhatsApp that I am on my way.”

Ambiguous senders or recipients require clarification. Metadata helpers use the usual tool-approval flow; then a separate full message review appears in Chat. Click **Approve and send** only after checking it. The system helper cannot send or approve messages itself. With system access off, the normal planner can prepare email or a chat already selected/listed in Messaging; it cannot discover arbitrary contacts.

Receipts distinguish **sent** (provider created a message), **accepted** (queued for processing), **failed**, and **uncertain**. None means the recipient read it. Unknown outcomes are not retried automatically. If interrupted during a send, check the native app/Sent folder before preparing another copy. A single persisted receipt survives JARVIS restarts; sends are serialized until their receipts are recorded. Unsent drafts are not restored after a backend restart.

## Privacy and removal

OAuth caches and the Beeper token are stored as owner-only files in the owner-only `~/.local/state/noctalia-jarvis/messaging/` directory. These are local plaintext credential files protected by filesystem permissions, not a hardware vault. No token is returned to the AI, widget state or logs. Providers and Beeper still receive requests made through their connectors.

Manual typed drafts stay in the UI until review and are not sent to an AI. Voice/AI-composed requests and task-relevant account/chat metadata can enter the selected AI provider's conversation. Exact pending reviews and currently listed chat metadata are present in JARVIS's private `status.json`; successful send summaries enter its normal local conversation history. The last receipt is stored separately in `~/.local/state/noctalia-jarvis/messaging-receipt.json` without the message body.

For terminal configuration:

```sh
~/.local/share/noctalia-jarvis/venv/bin/python ~/.local/share/noctalia/plugins/jarvis/messaging_auth.py status
~/.local/share/noctalia-jarvis/venv/bin/python ~/.local/share/noctalia/plugins/jarvis/messaging_auth.py remove ACCOUNT_ID
```

Removing a local record does not revoke provider consent. Revoke access in Google/Microsoft account security settings or Beeper's approved connections as appropriate. Do not remove credentials by asking an AI to inspect token files.

Tests use mocked accounts and network responses. No real email, Teams post or Beeper message is sent during installation or automated tests; end-to-end delivery still needs your account authorization and an explicitly approved test message.

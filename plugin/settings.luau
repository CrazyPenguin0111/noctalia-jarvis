local Jarvis = require("./common.luau")
local state = noctalia.state.get("status") or Jarvis.initial
local open = false
local modelDraft = state.model or ""
local modelRevision = 0
local lastProvider = state.provider_id or "openai"
local lastModel = state.model or ""
local nameDraft = state.preferred_name or ""
local lastName = nameDraft
local nameRevision = 0
local sensitivityDraft = state.wake_sensitivity or 50
local lastSensitivity = sensitivityDraft
local sensitivityEditing = false
local runtimeRunning = false
local runtimePending = nil
local runtimeNotice = ""
local runtimeError = false
local render
local dashboardVisible = noctalia.getConfig("appearance") ~= "icon" and noctalia.getConfig("dashboard_visible") ~= false
local appearance = (dashboardVisible and "Desktop dashboard on" or "Icon only · dashboard off") .. " · " .. tostring(noctalia.getConfig("icon_size") or 320) .. " px reactor"
local providers = {
  { id = "openai", name = "OpenAI", account = "ChatGPT / Codex", glyph = "cpu" },
  { id = "google", name = "Google", account = "Gemini", glyph = "world" },
  { id = "claude", name = "Anthropic", account = "Claude", glyph = "brain" },
}
local providerNames = { "OpenAI · ChatGPT / Codex", "Google · Gemini", "Anthropic · Claude" }

local function runtimeAction(action, confirmed)
  if runtimeRunning then return end
  if not confirmed and (Jarvis.active(state) or state.phase == "confirming" or state.pending ~= nil) then
    runtimePending = action
    runtimeError = false
    runtimeNotice = action == "restart" and "Restarting interrupts the current task and voice. Pending approval is discarded."
      or "Reloading closes widget dialogs. The backend task continues; reopen Chat to review any pending approval."
    render()
    return
  end
  runtimeRunning = true
  runtimePending = nil
  runtimeError = false
  runtimeNotice = action == "restart" and "Restarting JARVIS and checking readiness…" or "Requesting widget-only reload…"
  render()
  local arguments = { "/usr/bin/python3", noctalia.pluginDir() .. "/runtime_control.py", action }
  if confirmed then table.insert(arguments, "--confirm-busy") end
  local launched = noctalia.runAsync(arguments, function(result)
    runtimeRunning = false
    local decoded, response = false, nil
    if result and not result.timedOut and not result.stdoutTruncated and type(result.stdout) == "string" then
      decoded, response = pcall(noctalia.json.decode, result.stdout)
    end
    if decoded and type(response) == "table" and response.requires_confirmation == true
      and response.action == action and response.state == "confirmation_required" then
      runtimePending = action
      runtimeError = false
      runtimeNotice = response.error or "Confirm interrupting the current task before continuing."
    elseif decoded and type(response) == "table" and response.ok == true and response.action == action and result.exitCode == 0
      and response.state == (action == "restart" and "ready" or "requested") then
      runtimeError = false
      runtimeNotice = response.message or "Maintenance request accepted."
    else
      runtimeError = true
      runtimeNotice = decoded and type(response) == "table" and type(response.error) == "string" and response.error
        or "The maintenance result could not be verified. Check runtime status before retrying."
    end
    render()
  end, 60000)
  if not launched then
    runtimeRunning = false
    runtimeError = true
    runtimeNotice = "Could not launch maintenance. No automatic retry will be attempted."
    render()
  end
end

local function maintenanceCard()
  local children = {
    ui.label({ text = "Maintenance", fontSize = 13, fontWeight = "bold", color = Jarvis.colors.text }),
    ui.label({ text = "Restart only the assistant backend, or reload only this widget. Your preferences and saved conversations are retained; the desktop session is never restarted.", fontSize = 11, maxWidth = 500, color = Jarvis.colors.muted }),
    ui.row({ gap = 8 }, {
      ui.button({ key = "restart-jarvis", text = "Restart JARVIS", glyph = "refresh", variant = "outline", controlSize = "sm", enabled = not runtimeRunning and runtimePending == nil,
        onClick = function() runtimeAction("restart", false) end }),
      ui.button({ key = "reload-widget", text = "Reload widget", glyph = "refresh", variant = "outline", controlSize = "sm", enabled = not runtimeRunning and runtimePending == nil,
        onClick = function() runtimeAction("reload", false) end }),
    }),
  }
  if runtimeNotice ~= "" then
    table.insert(children, ui.label({ key = "runtime-notice", text = runtimeNotice, fontSize = 11, maxWidth = 500, maxLines = 4,
      color = runtimeError and Jarvis.colors.red or (runtimePending and Jarvis.colors.amber or Jarvis.colors.cyan) }))
  end
  if runtimePending then
    local action = runtimePending
    table.insert(children, ui.row({ key = "runtime-confirmation", gap = 8 }, {
      ui.button({ key = "runtime-confirm", text = action == "restart" and "Restart and interrupt" or "Reload widget now", variant = "outline", controlSize = "sm",
        onClick = function() runtimeAction(action, true) end }),
      ui.button({ key = "runtime-cancel", text = "Cancel", variant = "ghost", controlSize = "sm", onClick = function()
        runtimePending = nil
        runtimeNotice = "Maintenance cancelled."
        runtimeError = false
        render()
      end }),
    }))
  end
  return ui.column({ key = "maintenance", gap = 8, padding = 12, fill = "#102635", border = "#315569", radius = 14 }, children)
end

local function syncModelDraft()
  local provider = state.provider_id or "openai"
  local model = state.model or ""
  if provider ~= lastProvider or model ~= lastModel then
    lastProvider = provider
    lastModel = model
    modelDraft = model
    modelRevision += 1
  end
end

local function syncVoiceDrafts()
  local name = state.preferred_name or ""
  if name ~= lastName then
    lastName = name
    nameDraft = name
    nameRevision += 1
  end
  local sensitivity = state.wake_sensitivity or 50
  if sensitivity ~= lastSensitivity then
    lastSensitivity = sensitivity
    if not sensitivityEditing then sensitivityDraft = sensitivity end
  end
end

local function applyName(value)
  if type(value) == "string" then nameDraft = value end
  Jarvis.send("set-preferred-name", nameDraft:match("^%s*(.-)%s*$") or "")
end

local function applySensitivity()
  sensitivityEditing = false
  if sensitivityDraft ~= lastSensitivity then
    Jarvis.send("set-wake-sensitivity", tostring(sensitivityDraft))
  end
end

local function voiceCard()
  return ui.column({ key = "voice-personalization", gap = 8, padding = 12, fill = "#102635", border = "#315569", radius = 14 }, {
    ui.label({ text = "Voice & personalization", fontSize = 13, fontWeight = "bold", color = Jarvis.colors.text }),
    ui.label({ text = "What should JARVIS call you?", fontSize = 12, color = Jarvis.colors.text }),
    ui.row({ gap = 8, align = "center" }, {
      ui.input({ key = "preferred-name-" .. tostring(nameRevision), value = nameDraft,
        placeholder = "Your name or preferred form of address", flexGrow = 1, controlSize = "sm",
        onChange = function(value) nameDraft = value end, onSubmit = applyName }),
      ui.button({ key = "apply-preferred-name", text = "Apply", variant = "primary", controlSize = "sm", onClick = function() applyName() end }),
    }),
    ui.label({ text = "Used in greetings and new AI replies across providers. Up to 60 characters; leave blank for no preferred name.", fontSize = 10, maxWidth = 500, color = Jarvis.colors.muted }),
    ui.row({ gap = 8, align = "center" }, {
      ui.label({ text = "Voice activation sensitivity", fontSize = 12, flexGrow = 1, color = Jarvis.colors.text }),
      ui.label({ key = "wake-sensitivity-value", text = tostring(sensitivityDraft) .. " / 100 · " .. string.format("%.2g", 2 ^ ((sensitivityDraft - 50) / 25)) .. "× input", fontSize = 11, color = Jarvis.colors.cyan }),
    }),
    ui.slider({ key = "wake-sensitivity", min = 0, max = 100, step = 1, value = sensitivityDraft, controlSize = "sm",
      onChange = function(value)
        local sensitivity = tonumber(value)
        if not sensitivity or sensitivity ~= sensitivity or sensitivity < 0 or sensitivity > 100 then return end
        sensitivityDraft = math.floor(sensitivity + 0.5)
        sensitivityEditing = true
        render()
      end,
      onDragEnd = applySensitivity }),
    ui.row({ gap = 8, align = "center" }, {
      ui.label({ text = "Less sensitive", fontSize = 10, color = Jarvis.colors.muted }),
      ui.spacer({ flexGrow = 1 }),
      ui.button({ key = "reset-wake-sensitivity", text = "Reset to 50", variant = "ghost", controlSize = "sm", onClick = function()
        sensitivityDraft = 50
        applySensitivity()
        render()
      end }),
      ui.spacer({ flexGrow = 1 }),
      ui.label({ text = "More sensitive", fontSize = 10, color = Jarvis.colors.muted }),
    }),
    ui.label({ key = "wake-sensitivity-help", text = "Release to save. Higher values boost quiet speech; above 50 also make wake detection more sensitive. Hey Jarvis address verification is still required. Background speech may trigger more often. System microphone volume is unchanged; active requests aren't interrupted.", fontSize = 10, maxWidth = 500, color = Jarvis.colors.muted }),
  })
end

local function applyModel()
  Jarvis.send("set-model", modelDraft:match("^%s*(.-)%s*$") or "")
end

local function modelCard()
  local presets = { { label = "Provider default", value = "" } }
  if state.provider_id == "claude" then
    table.insert(presets, { label = "Sonnet", value = "sonnet" })
    table.insert(presets, { label = "Opus", value = "opus" })
    table.insert(presets, { label = "Haiku", value = "haiku" })
  elseif state.provider_id == "google" then
    table.insert(presets, { label = "Auto", value = "auto" })
    table.insert(presets, { label = "Pro", value = "pro" })
    table.insert(presets, { label = "Flash", value = "flash" })
    table.insert(presets, { label = "Flash Lite", value = "flash-lite" })
  else
    table.insert(presets, { label = "GPT-6.3 Astra", value = "gpt-6.3-astra" })
  end
  local labels = {}
  local selectedIndex = nil
  local model = state.model or ""
  for index, preset in ipairs(presets) do
    table.insert(labels, preset.label)
    if preset.value == model then
      selectedIndex = index - 1
    end
  end
  if selectedIndex == nil then
    table.insert(presets, { label = "Custom: " .. model, value = model })
    table.insert(labels, "Custom: " .. model)
    selectedIndex = #presets - 1
  end
  local enabled = not Jarvis.active(state) and state.phase ~= "confirming"
  return ui.column({ key = "model-settings", gap = 8, padding = 12, fill = "#102635", radius = 14, border = "#315569" }, {
    ui.label({ text = "Model", fontSize = 13, fontWeight = "bold", color = Jarvis.colors.text }),
    ui.select({
      key = "model-preset-" .. (state.provider_id or "openai"),
      options = labels,
      selectedIndex = selectedIndex,
      enabled = enabled,
      controlSize = "sm",
      onChange = function(index)
        local preset = presets[(tonumber(index) or -1) + 1]
        if preset then
          Jarvis.send("set-model", preset.value)
        end
      end,
    }),
    ui.row({ gap = 8, align = "center" }, {
      ui.input({
        key = "model-id-" .. tostring(modelRevision),
        value = modelDraft,
        placeholder = "Custom model ID, or blank for default",
        flexGrow = 1,
        controlSize = "sm",
        enabled = enabled,
        onChange = function(value) modelDraft = value end,
        onSubmit = applyModel,
      }),
      ui.button({ text = "Apply", variant = "primary", controlSize = "sm", enabled = enabled, onClick = applyModel }),
    }),
    ui.label({ text = "Saved per provider. Model access depends on your account.", fontSize = 10, maxWidth = 500, color = Jarvis.colors.muted }),
  })
end

local function accountCard(provider)
  local accounts = type(state.accounts) == "table" and state.accounts or {}
  local account = accounts[provider.id]
  local known = type(account) == "table"
  local installed = known and account.installed == true
  local authenticated = known and account.authenticated == true
  local configured = known and account.configured == true
  local badge = "Checking account"
  if known then
    badge = authenticated and "Connected" or (configured and "Configured" or (installed and "Not signed in" or "CLI unavailable"))
  end
  local detail = known and account.status or "Refresh to check the installed client and account."
  if type(detail) ~= "string" or detail == "" then
    detail = authenticated and "Your existing account is ready." or "Sign in through the provider's official client."
  end
  return ui.column({
    key = "account-" .. provider.id,
    gap = 8,
    padding = 12,
    fill = "#0c2231",
    border = state.provider_id == provider.id and "#40768e" or "#233f50",
    radius = 14,
  }, {
    ui.row({ gap = 10, align = "center" }, {
      ui.glyph({ name = provider.glyph, size = 24, color = Jarvis.colors.cyan }),
      ui.column({ gap = 2, flexGrow = 1 }, {
        ui.label({ text = provider.name, fontSize = 15, fontWeight = "bold", color = Jarvis.colors.text }),
        ui.label({ text = provider.account, fontSize = 11, color = Jarvis.colors.muted }),
      }),
      ui.label({ text = badge, fontSize = 10, color = authenticated and Jarvis.colors.cyan or Jarvis.colors.muted }),
      ui.button({
        text = authenticated and "Sign in again" or "Sign in",
        glyph = "login",
        variant = "outline",
        controlSize = "sm",
        enabled = installed and not Jarvis.active(state) and state.phase ~= "confirming",
        onClick = function() Jarvis.send("login", provider.id) end,
      }),
    }),
    ui.label({ text = detail, fontSize = 11, maxWidth = 500, maxLines = 2, color = Jarvis.colors.muted }),
  })
end

render = function()
  if not open then
    return
  end
  local selectedIndex = 0
  local cards = {
    voiceCard(),
    maintenanceCard(),
    ui.column({ key = "messaging-settings", gap = 8, padding = 12, fill = "#102635", border = "#315569", radius = 14 }, {
      ui.label({ text = "Messaging accounts", fontSize = 13, fontWeight = "bold", color = Jarvis.colors.text }),
      ui.label({ text = "Separate from your AI accounts. Connect Gmail, Outlook, Teams work/school chats, or personal chats through Beeper. Every message requires an exact-content review before sending.", fontSize = 11, maxWidth = 500, color = Jarvis.colors.muted }),
      ui.button({ key = "messaging-accounts", text = "Messaging accounts", glyph = "messages", variant = "outline", controlSize = "sm", onClick = Jarvis.openMessaging }),
    }),
    ui.column({ key = "system-access", gap = 8, padding = 12, fill = "#102635", border = "#315569", radius = 14 }, {
      ui.row({ gap = 12, align = "center" }, {
        ui.label({ text = "Codex system access", fontSize = 13, fontWeight = "bold", flexGrow = 1, color = Jarvis.colors.text }),
        ui.toggle({ key = "system-access-toggle", checked = state.system_access_enabled == true,
          enabled = state.system_access_enabled == true or (not Jarvis.active(state) and state.phase ~= "confirming"),
          onChange = function(value) Jarvis.send("set-system-access", value == "true" and (state.system_access_mode == "sudo" and "sudo" or "approve") or "off") end }),
      }),
      ui.select({ key = "system-approval-mode", options = { "Ask before changes", "Ask only for administrator commands" },
        selectedIndex = state.system_access_mode == "sudo" and 1 or 0, controlSize = "sm",
        enabled = state.system_access_enabled == true and not Jarvis.active(state) and state.phase ~= "confirming",
        onChange = function(index)
          if tonumber(index) == 0 then Jarvis.send("set-system-access", "approve")
          elseif tonumber(index) == 1 then Jarvis.send("set-system-access", "sudo") end
        end }),
      ui.label({ text = state.system_access_mode == "sudo"
        and "OpenAI only. Full access as your user: requested file changes, deletions and network access run without extra prompts. Direct administrator commands need approval; OS authentication remains unchanged. Command rules are not a security sandbox. Email/message sending keeps its separate review. Turning this off cancels the current task."
        or "OpenAI only. Inspect files and run system tasks, with explicit approval for changes and elevated commands. Admin authentication stays in the system dialog. Turning this off cancels the current task.", fontSize = 11, maxWidth = 500, color = Jarvis.colors.muted }),
    }),
    modelCard(),
  }
  for index, provider in ipairs(providers) do
    if provider.id == state.provider_id then
      selectedIndex = index - 1
    end
    table.insert(cards, accountCard(provider))
  end
  local children = {
    ui.row({ key = "header", gap = 10, align = "center" }, {
      ui.glyph({ name = "settings", size = 26, color = Jarvis.colors.cyan }),
      ui.label({ text = "J.A.R.V.I.S settings", fontSize = 22, fontWeight = "bold", color = Jarvis.colors.text, flexGrow = 1 }),
      ui.button({ glyph = "x", tooltip = "Close settings", variant = "ghost", controlSize = "sm", onClick = function() panel.close() end }),
    }),
    ui.label({
      text = "Manage the assistant and its separate messaging connections. AI accounts use their official sign-in screens.",
      fontSize = 12,
      maxWidth = 536,
      color = Jarvis.colors.muted,
    }),
    ui.row({ key = "provider-choice", gap = 12, align = "center" }, {
      ui.label({ text = "AI provider", fontSize = 12, color = Jarvis.colors.text }),
      ui.select({
        key = "provider",
        options = providerNames,
        selectedIndex = selectedIndex,
        flexGrow = 1,
        enabled = not Jarvis.active(state) and state.phase ~= "confirming",
        onChange = function(index)
          local provider = providers[(tonumber(index) or -1) + 1]
          if provider then
            Jarvis.send("set-provider", provider.id)
          end
        end,
      }),
    }),
    ui.label({ text = "Changing provider starts a new conversation.", fontSize = 11, color = Jarvis.colors.muted }),
    ui.scroll({ key = "accounts", flexGrow = 1, gap = 10, padding = 2 }, cards),
    ui.row({ key = "appearance", gap = 10, align = "center", padding = 10, fill = "#102635", radius = 12 }, {
      ui.column({ gap = 3, flexGrow = 1 }, {
        ui.label({ text = "Widget appearance", fontSize = 12, fontWeight = "bold", color = Jarvis.colors.text }),
        ui.label({ text = appearance, fontSize = 11, color = Jarvis.colors.muted }),
      }),
      ui.button({ text = "Appearance options", glyph = "palette", variant = "outline", controlSize = "sm", onClick = function() noctalia.openSettings() end }),
    }),
  }
  if state.error and state.error ~= "" then
    table.insert(children, ui.label({ key = "settings-error", text = state.error, fontSize = 12, maxWidth = 536, maxLines = 2, color = Jarvis.colors.red }))
  end
  if state.auth_notice and state.auth_notice ~= "" then
    table.insert(children, ui.label({ key = "auth-notice", text = state.auth_notice, fontSize = 12, maxWidth = 536, maxLines = 3, color = Jarvis.colors.cyan }))
  end
  table.insert(children, ui.label({
    text = "Sign in opens a terminal and your browser. Return here and refresh after completing sign-in. No passwords are entered into this widget.",
    fontSize = 11,
    maxWidth = 536,
    color = Jarvis.colors.muted,
  }))
  table.insert(children, ui.row({ key = "footer", gap = 8, align = "center" }, {
    ui.button({ text = "Back to Chat", glyph = "arrow-left", variant = "ghost", controlSize = "sm", onClick = Jarvis.openChat }),
    ui.spacer({ flexGrow = 1 }),
    ui.button({ text = "Refresh accounts", glyph = "refresh", variant = "primary", controlSize = "sm", onClick = function() Jarvis.send("accounts") end }),
  }))
  panel.render(ui.column({ key = "jarvis-settings", gap = 12, padding = 12, flexGrow = 1, fill = Jarvis.colors.background, radius = 20 }, children))
end

function onOpen()
  open = true
  state = noctalia.state.get("status") or state
  syncModelDraft()
  syncVoiceDrafts()
  render()
  Jarvis.send("accounts")
end

function onClose()
  open = false
  sensitivityEditing = false
  runtimePending = nil
  if not runtimeRunning then runtimeNotice = "" end
end

function update()
end

noctalia.state.watch("status", function(value)
  if type(value) == "table" then
    state = value
    syncModelDraft()
    syncVoiceDrafts()
    render()
  end
end)

noctalia.setUpdateInterval(60000)

local Jarvis = require("./common.luau")
local state = noctalia.state.get("status") or Jarvis.initial
local open = false
local selectedAccountId = ""
local draftRevision = 0
local drafts = {}
local localError = ""
local setupExpanded = false
local render
local providers = {
  { id = "gmail", name = "Gmail" },
  { id = "outlook", name = "Outlook" },
  { id = "teams", name = "Teams" },
  { id = "beeper", name = "Beeper" },
}

local function messagingState()
  return type(state.messaging) == "table" and state.messaging or {}
end

local function accounts()
  local result = {}
  local known = {}
  local source = messagingState().accounts
  for _, account in ipairs(type(source) == "table" and source or {}) do
    if type(account) == "table" and type(account.id) == "string" and account.id ~= "" and not known[account.id] then
      known[account.id] = true
      table.insert(result, account)
    end
  end
  return result
end

local function selectedAccount()
  for _, account in ipairs(accounts()) do
    if account.id == selectedAccountId then return account end
  end
  return nil
end

local function capability(account, requested)
  if not account or type(account.capabilities) ~= "table" then return false end
  for _, value in ipairs(account.capabilities) do
    if value == requested then return true end
  end
  return false
end

local function draft()
  if not drafts[selectedAccountId] then
    drafts[selectedAccountId] = { recipient = "", subject = "", text = "", query = "", chat_id = "" }
  end
  return drafts[selectedAccountId]
end

local function busy()
  return messagingState().busy == true or Jarvis.active(state) or state.phase == "confirming" or state.pending ~= nil
end

local function availableChats()
  local messaging = messagingState()
  local result = {}
  local known = {}
  if messaging.chat_account_id ~= selectedAccountId then return result end
  for _, chat in ipairs(type(messaging.chats) == "table" and messaging.chats or {}) do
    if type(chat) == "table" and type(chat.id) == "string" and chat.id ~= "" and not known[chat.id] then
      known[chat.id] = true
      table.insert(result, chat)
    end
  end
  return result
end

local function selectedChat()
  for _, chat in ipairs(availableChats()) do
    if chat.id == draft().chat_id then return chat end
  end
  return nil
end

local function sendJson(action, payload)
  if busy() then return false end
  local encoded, value = pcall(noctalia.json.encode, payload)
  if not encoded or type(value) ~= "string" then
    localError = "Could not prepare this request. Your draft has not been sent."
    render()
    return false
  end
  localError = ""
  Jarvis.send(action, value)
  return true
end

local function loadChats()
  local account = selectedAccount()
  if not account or account.status ~= "connected" or not capability(account, "chat") then return end
  sendJson("messaging-chats", { account_id = account.id, query = draft().query:match("^%s*(.-)%s*$") or "" })
end

local function canPrepare()
  local account = selectedAccount()
  if busy() or not account or account.status ~= "connected" or draft().text:match("^%s*$") then return false end
  if capability(account, "email") then return not draft().recipient:match("^%s*$") end
  return capability(account, "chat") and selectedChat() ~= nil
end

local function prepare()
  if not canPrepare() then return end
  local account = selectedAccount()
  local payload = { account_id = account.id, text = draft().text }
  if capability(account, "email") then
    payload.recipient = draft().recipient:match("^%s*(.-)%s*$") or ""
    payload.subject = draft().subject
  else
    payload.chat_id = selectedChat().id
  end
  if sendJson("messaging-prepare", payload) then Jarvis.openChat() end
end

local function setupCard()
  if selectedAccount() and not setupExpanded then
    return ui.row({ key = "messaging-setup-collapsed", gap = 10, padding = 10, align = "center", fill = "#102635", border = "#315569", radius = 12 }, {
      ui.label({ text = "Account setup", fontSize = 12, color = Jarvis.colors.muted, flexGrow = 1 }),
      ui.button({ key = "messaging-expand-setup", text = "Add another account", glyph = "plus", variant = "outline", controlSize = "sm", enabled = not busy(),
        onClick = function() setupExpanded = true; render() end }),
    })
  end
  local buttons = {}
  for _, provider in ipairs(providers) do
    local identifier = provider.id
    table.insert(buttons, ui.button({ key = "connect-" .. identifier, text = "Add " .. provider.name, variant = "outline", controlSize = "sm", enabled = not busy(),
      onClick = function() if not busy() then Jarvis.send("messaging-connect", identifier) end end }))
  end
  return ui.column({ key = "messaging-setup", gap = 8, padding = 12, fill = "#102635", border = "#315569", radius = 12 }, {
    ui.row({ gap = 8, align = "center" }, {
      ui.label({ text = "Connect an account", fontSize = 13, fontWeight = "bold", color = Jarvis.colors.text, flexGrow = 1 }),
      ui.button({ key = "messaging-collapse-setup", text = "Hide setup", variant = "ghost", controlSize = "sm", visible = selectedAccount() ~= nil,
        onClick = function() setupExpanded = false; render() end }),
    }),
    ui.row({ gap = 6 }, buttons),
    ui.label({ text = "Setup opens a terminal and official authorization screens. Gmail needs a Google OAuth desktop client; Outlook and Teams need a Microsoft app registration. Enter credentials only in setup, never in Chat.", fontSize = 11, maxWidth = 558, color = Jarvis.colors.muted }),
    ui.label({ text = "Beeper must be running with its desktop API enabled and your chat accounts connected. Teams supports existing work/school chats; personal Teams is not supported here.", fontSize = 11, maxWidth = 558, color = Jarvis.colors.muted }),
  })
end

local function accountCard()
  local known = accounts()
  local options = { "Choose an account" }
  local selectedIndex = 0
  for index, account in ipairs(known) do
    local label = type(account.label) == "string" and account.label ~= "" and account.label or account.id
    local provider = type(account.provider) == "string" and account.provider or "account"
    local status = account.status == "connected" and "Authorized" or "Not ready"
    table.insert(options, label .. " · " .. provider .. " · " .. status)
    if account.id == selectedAccountId then selectedIndex = index end
  end
  local account = selectedAccount()
  local detail = "No accounts are set up yet. Add an account above, finish setup, then choose Refresh."
  if #known > 0 then detail = "Select the exact sending account. Saved authorization is not a live delivery check." end
  if account then
    local address = type(account.address) == "string" and account.address or ""
    detail = account.status == "connected" and "Saved authorization available" or "Account is not ready; complete setup and refresh"
    if address ~= "" then detail = detail .. " · " .. address end
  end
  return ui.column({ key = "messaging-account", gap = 8, padding = 12, fill = "#0c2231", border = "#233f50", radius = 12 }, {
    ui.label({ text = "Sending account", fontSize = 13, fontWeight = "bold", color = Jarvis.colors.text }),
    ui.select({ key = "messaging-account-choice", options = options, selectedIndex = selectedIndex, controlSize = "sm", enabled = not busy(),
      onChange = function(index)
        if busy() then return end
        local account = known[tonumber(index) or 0]
        selectedAccountId = account and account.id or ""
        draftRevision += 1
        setupExpanded = false
        localError = ""
        render()
      end }),
    ui.label({ text = detail, fontSize = 11, maxWidth = 558, maxLines = 3, color = Jarvis.colors.muted }),
  })
end

local function composeCard()
  local account = selectedAccount()
  if not account then return nil end
  local email = capability(account, "email")
  local chat = capability(account, "chat")
  if not email and not chat then
    return ui.label({ key = "unsupported-capability", text = "This account has no supported messaging capability. Refresh after completing setup.", fontSize = 12, maxWidth = 558, color = Jarvis.colors.amber })
  end
  local enabled = not busy() and account.status == "connected"
  local fields = { ui.label({ text = email and "Email draft" or "Chat draft", fontSize = 13, fontWeight = "bold", color = Jarvis.colors.text }) }
  local currentDraft = draft()
  if email then
    table.insert(fields, ui.input({ key = "recipient-" .. tostring(draftRevision), value = currentDraft.recipient, placeholder = "Recipient email address", controlSize = "sm", enabled = enabled,
      onChange = function(value) currentDraft.recipient = value; render() end }))
    table.insert(fields, ui.input({ key = "subject-" .. tostring(draftRevision), value = currentDraft.subject, placeholder = "Subject", controlSize = "sm", enabled = enabled,
      onChange = function(value) currentDraft.subject = value end }))
  else
    table.insert(fields, ui.row({ gap = 8, align = "center" }, {
      ui.input({ key = "chat-query-" .. tostring(draftRevision), value = currentDraft.query, placeholder = "Find an existing chat", controlSize = "sm", flexGrow = 1, enabled = enabled,
        onChange = function(value) currentDraft.query = value end, onSubmit = loadChats }),
      ui.button({ key = "load-chats", text = "Load / search", variant = "outline", controlSize = "sm", enabled = enabled, onClick = loadChats }),
    }))
    local chats = availableChats()
    local options = { "Choose a loaded chat" }
    local selectedIndex = 0
    for index, conversation in ipairs(chats) do
      table.insert(options, type(conversation.title) == "string" and conversation.title ~= "" and conversation.title or conversation.id)
      if currentDraft.chat_id == conversation.id then selectedIndex = index end
    end
    table.insert(fields, ui.select({ key = "chat-choice-" .. tostring(draftRevision), options = options, selectedIndex = selectedIndex, controlSize = "sm", enabled = enabled and #chats > 0,
      onChange = function(index)
        if not enabled or busy() then return end
        local selected = chats[tonumber(index) or 0]
        currentDraft.chat_id = selected and selected.id or ""
        render()
      end }))
    local selected = selectedChat()
    local detail = "Chat lists load only when you choose Load / search. No inbox polling runs in the background."
    if selected then
      detail = type(selected.detail) == "string" and selected.detail or (type(selected.title) == "string" and selected.title or selected.id)
    end
    table.insert(fields, ui.label({ key = "chat-detail", text = detail, fontSize = 11, maxWidth = 558, maxLines = 3, color = Jarvis.colors.muted }))
  end
  table.insert(fields, ui.input({ key = "message-body-" .. tostring(draftRevision), value = currentDraft.text, placeholder = "Write the exact message to review…", multiline = true, submitOnEnter = false, height = 150, fontSize = 13, enabled = enabled,
    onChange = function(value) currentDraft.text = value; render() end }))
  table.insert(fields, ui.label({ text = "This draft stays local until you choose Review message. Review the exact account, destination and text in Chat; nothing is sent until you approve there.", fontSize = 11, maxWidth = 558, color = Jarvis.colors.muted }))
  return ui.column({ key = "messaging-compose", gap = 8, padding = 12, fill = "#102635", border = "#315569", radius = 12 }, fields)
end

render = function()
  if not open then return end
  local messaging = messagingState()
  local cards = {}
  for _, notice in ipairs({ { key = "messaging-error", value = messaging.error, color = Jarvis.colors.red }, { key = "messaging-backend-error", value = state.error, color = Jarvis.colors.red }, { key = "messaging-local-error", value = localError, color = Jarvis.colors.red }, { key = "messaging-notice", value = messaging.notice, color = Jarvis.colors.cyan } }) do
    if type(notice.value) == "string" and notice.value ~= "" then
      table.insert(cards, ui.label({ key = notice.key, text = notice.value, fontSize = 12, maxWidth = 582, color = notice.color }))
    end
  end
  table.insert(cards, setupCard())
  table.insert(cards, accountCard())
  local compose = composeCard()
  if compose then table.insert(cards, compose) end
  panel.render(ui.column({ key = "jarvis-messaging", gap = 12, padding = 12, flexGrow = 1, fill = Jarvis.colors.background, radius = 20 }, {
    ui.row({ gap = 10, align = "center" }, {
      ui.glyph({ name = "messages", size = 26, color = Jarvis.colors.cyan }),
      ui.label({ text = "Messaging", fontSize = 22, fontWeight = "bold", color = Jarvis.colors.text, flexGrow = 1 }),
      ui.button({ glyph = "x", tooltip = "Close messaging", variant = "ghost", controlSize = "sm", onClick = function() panel.close() end }),
    }),
    ui.label({ text = "Your accounts, with a separate approval for every message. Account setup does not grant permission to send automatically.", fontSize = 12, maxWidth = 600, color = Jarvis.colors.muted }),
    ui.scroll({ key = "messaging-content", gap = 10, padding = 2, flexGrow = 1 }, cards),
    ui.row({ gap = 8, align = "center" }, {
      ui.button({ key = "messaging-back", text = "Settings", glyph = "settings", variant = "ghost", controlSize = "sm", onClick = Jarvis.openSettings }),
      ui.button({ key = "messaging-refresh", text = messaging.busy and "Working…" or "Refresh", glyph = "refresh", variant = "outline", controlSize = "sm", enabled = not busy(),
        onClick = function() if not busy() then Jarvis.send("messaging-refresh") end end }),
      ui.spacer({ flexGrow = 1 }),
      ui.button({ key = "messaging-review", text = "Review message", glyph = "arrow-right", variant = "primary", controlSize = "sm", enabled = canPrepare(), onClick = prepare }),
    }),
  }))
end

function onOpen()
  open = true
  state = noctalia.state.get("status") or state
  render()
end

function onClose()
  open = false
end

function update()
end

noctalia.state.watch("status", function(value)
  if type(value) ~= "table" then return end
  state = value
  render()
end)

noctalia.setUpdateInterval(60000)

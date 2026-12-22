local Jarvis = require("./common.luau")
local state = noctalia.state.get("status") or Jarvis.initial
local open = false
local draft = ""
local inputRevision = 0
local scrollRevision = 0
local elapsed = 0
local frameBudget = 0
local lastConversation = ""

local function submit()
  if draft:match("^%s*$") or Jarvis.active(state) or state.phase == "confirming" then
    return
  end
  Jarvis.send("ask", draft)
  draft = ""
  inputRevision += 1
end

local render
local copyStatus = {}

local function copyReply(index, conversationId, count)
  if conversationId ~= state.conversation_id or count ~= state.conversation_message_count then return end
  local request = { index = index, label = "Copying…" }
  copyStatus = request
  local function finish(result)
    if copyStatus ~= request then return end
    request.label = type(result) == "table" and result.exitCode == 0 and not result.timedOut and "Copied" or "Copy failed"
    render()
  end
  local ok, launched = pcall(noctalia.runAsync, {
    "/usr/bin/python3", noctalia.pluginDir() .. "/copy_reply.py",
    tostring(conversationId), tostring(count), tostring(index),
  }, finish)
  if not ok or not launched then finish(nil) else render() end
end

local function conversation()
  local conversationId, count = state.conversation_id, state.conversation_message_count
  local rows = {}
  local history = type(state.history) == "table" and state.history or {}
  local startIndex = math.max(1, #history - 49)
  if (tonumber(state.conversation_message_count) or #history) > 50 then
    table.insert(rows, ui.label({ key = "history-limit", text = "Showing the latest 50 messages in this saved conversation.", fontSize = 11, color = Jarvis.colors.muted, maxWidth = 472 }))
  end
  for index = startIndex, #history do
    local message = history[index]
    if type(message) == "table" and type(message.content) == "string" and message.content ~= "" then
      local fromUser = message.role == "user"
      table.insert(rows, ui.column({
        key = "message-" .. tostring(index),
        gap = 6,
        padding = 12,
        radius = 12,
        fill = fromUser and "#132d3e" or "#0a1c29",
        border = fromUser and "#285067" or "#193648",
      }, {
        ui.row({ gap = 8, align = "center" }, {
          ui.label({
            text = fromUser and "YOU" or "J.A.R.V.I.S",
            fontSize = 10,
            fontWeight = "bold",
            flexGrow = 1,
            color = fromUser and Jarvis.colors.muted or Jarvis.colors.cyan,
          }),
          message.role == "assistant" and ui.button({
            key = "copy-reply-" .. tostring(index),
            text = copyStatus.index == index and copyStatus.label or "Copy", glyph = "copy", tooltip = "Copy full reply",
            variant = "ghost", controlSize = "sm",
            onClick = function() copyReply(index, conversationId, count) end,
          }) or nil,
        }),
        ui.label({ text = message.content, fontSize = 13, maxWidth = 472, color = Jarvis.colors.text }),
      }))
    end
  end
  if #rows == 0 then
    table.insert(rows, ui.column({ key = "welcome", gap = 14, padding = 18 }, {
      ui.label({ text = "At your service.", fontSize = 24, fontWeight = "bold", color = Jarvis.colors.text }),
      ui.label({
        text = "Speak naturally or type below. I can answer questions and help with your desktop.",
        fontSize = 13,
        color = Jarvis.colors.muted,
        maxWidth = 450,
      }),
      ui.button({
        text = "What can you do?",
        glyph = "sparkles",
        variant = "outline",
        enabled = not Jarvis.active(state),
        onClick = function() Jarvis.send("ask", "What can you help me do on this desktop?") end,
      }),
      ui.label({
        text = state.wake_enabled and "Wake phrase is on: say Hey Jarvis, then your question. Wake detection stays on this computer." or "Wake phrase is off. Click Talk to record. App launches and links ask for your approval.",
        fontSize = 11,
        maxWidth = 450,
        color = Jarvis.colors.muted,
      }),
    }))
  end
  if state.transcript and state.transcript ~= "" and Jarvis.active(state) then
    table.insert(rows, ui.label({
      key = "live-transcript",
      text = state.transcript,
      fontSize = 12,
      maxWidth = 494,
      color = Jarvis.colors.muted,
    }))
  end
  return rows
end

render = function()
  if not open then
    return
  end
  local content = {
    ui.row({ key = "header", gap = 12, align = "center" }, {
      Jarvis.reactor(state, elapsed, 76),
      ui.column({ gap = 5, flexGrow = 1 }, {
        ui.label({ text = "J.A.R.V.I.S", fontSize = 25, fontWeight = "bold", color = Jarvis.colors.text }),
        ui.label({ text = Jarvis.phaseLabel(state), fontSize = 10, fontWeight = "bold", color = Jarvis.accent(state) }),
      }),
      ui.button({
        key = "wake-toggle",
        glyph = "ear",
        tooltip = state.wake_enabled and "Turn off listening for Hey Jarvis" or "Listen locally for Hey Jarvis",
        selected = state.wake_enabled == true,
        variant = "ghost",
        controlSize = "sm",
        onClick = function() Jarvis.send("toggle-wake") end,
      }),
      ui.button({
        glyph = state.voice_enabled == false and "volume-off" or "volume",
        tooltip = state.voice_enabled == false and "Enable spoken replies" or "Mute spoken replies",
        variant = "ghost",
        controlSize = "sm",
        onClick = function() Jarvis.send("toggle-voice") end,
      }),
      ui.button({
        key = "settings",
        glyph = "settings",
        tooltip = "AI accounts, appearance and settings",
        variant = "ghost",
        controlSize = "sm",
        onClick = Jarvis.openSettings,
      }),
      ui.button({ key = "messaging", glyph = "mail", tooltip = "Messaging accounts and drafts", variant = "ghost", controlSize = "sm", onClick = Jarvis.openMessaging }),
      ui.button({
        glyph = "trash",
        tooltip = "Clear this conversation",
        variant = "ghost",
        controlSize = "sm",
        enabled = not Jarvis.active(state),
        onClick = function() Jarvis.send("clear") end,
      }),
      ui.button({ glyph = "x", tooltip = "Close", variant = "ghost", controlSize = "sm", onClick = function() panel.close() end }),
    }),
    ui.separator({ thickness = 1, spacing = 0, color = Jarvis.colors.line }),
    ui.row({ key = "conversation-navigation", gap = 8, align = "center", visible = state.phase ~= "confirming" }, {
      ui.button({ text = "Conversations", glyph = "history", variant = "ghost", controlSize = "sm", onClick = Jarvis.openHistory }),
      ui.spacer({ flexGrow = 1 }),
      ui.button({ text = "New chat", glyph = "plus", variant = "outline", controlSize = "sm", enabled = not Jarvis.active(state) and state.phase ~= "confirming", onClick = function() Jarvis.send("new-chat") end }),
    }),
    ui.scroll({
      key = "conversation",
      flexGrow = 1,
      gap = 10,
      stickToBottom = true,
      scrollToBottomRev = scrollRevision,
      padding = 4,
    }, conversation()),
  }
  if state.error and state.error ~= "" then
    table.insert(content, ui.label({ key = "error", text = state.error, fontSize = 12, color = Jarvis.colors.red, maxWidth = 512, maxLines = 3 }))
  end
  if state.phase == "confirming" then
    local pending = type(state.pending) == "table" and state.pending or {}
    table.insert(content, ui.column({ key = "approval", gap = 10, padding = 12, fill = "#302a1d", radius = 12, border = "#6b5838" }, {
      ui.label({ text = "YOUR APPROVAL", fontSize = 10, fontWeight = "bold", color = Jarvis.colors.amber }),
      ui.label({ text = Jarvis.summary(state), fontSize = 13, maxWidth = 486, maxLines = 4, color = Jarvis.colors.text }),
      ui.column({ key = "approval-detail-viewport", height = 180, visible = pending.type == "system" or pending.type == "message", clip = true }, {
        ui.scroll({ key = "approval-detail-" .. tostring(pending.approval_id or "desktop"), flexGrow = 1, padding = 4 }, {
          ui.label({ text = pending.detail or "", fontSize = 11, fontFamily = "DejaVu Sans Mono", maxWidth = 470, color = Jarvis.colors.text }),
        }),
      }),
      Jarvis.approval(state),
    }))
  elseif Jarvis.active(state) then
    table.insert(content, ui.row({ key = "activity", gap = 10, align = "center" }, {
      Jarvis.waveform(state, elapsed, 120, 24),
      ui.label({ text = state.title or Jarvis.phaseLabel(state), fontSize = 11, maxWidth = 370, maxLines = 1, color = Jarvis.colors.muted }),
    }))
  end
  table.insert(content, ui.column({ key = "composer", gap = 8, padding = 10, fill = "#102635", border = "#315569", radius = 14, visible = state.phase ~= "confirming" }, {
    ui.input({
      key = "draft-" .. tostring(inputRevision),
      value = draft,
      placeholder = "Ask J.A.R.V.I.S anything...",
      fontSize = 13,
      multiline = true,
      submitOnEnter = true,
      frameVisible = false,
      focus = state.phase ~= "confirming",
      height = 54,
      enabled = not Jarvis.active(state) and state.phase ~= "confirming",
      onChange = function(value) draft = value end,
      onSubmit = function() submit(); render() end,
    }),
    ui.row({ gap = 8, align = "center" }, {
      ui.button({
        text = Jarvis.listenLabel(state),
        glyph = Jarvis.listenGlyph(state),
        variant = "secondary",
        controlSize = "sm",
        enabled = state.phase ~= "confirming",
        onClick = function() Jarvis.listen(state) end,
      }),
      ui.spacer({ flexGrow = 1 }),
      ui.button({
        text = "Send",
        glyph = "arrow-up",
        variant = "primary",
        controlSize = "sm",
        enabled = not Jarvis.active(state) and state.phase ~= "confirming",
        onClick = function() submit(); render() end,
      }),
    }),
  }))
  table.insert(content, ui.label({ text = (state.provider or "ChatGPT · Codex") .. " · Local speech · AI-generated voice", fontSize = 10, color = Jarvis.colors.muted, textAlign = "center" }))
  panel.render(ui.column({ key = "jarvis-chat", gap = 12, padding = 12, flexGrow = 1, fill = Jarvis.colors.background, radius = 20 }, content))
end

function onOpen()
  open = true
  state = noctalia.state.get("status") or state
  panel.setNeedsFrameTick(Jarvis.active(state))
  render()
end

function onClose()
  copyStatus = {}
  open = false
  panel.setNeedsFrameTick(false)
end

function onFrameTick(deltaMs)
  local delta = math.min(tonumber(deltaMs) or 0, 200) / 1000
  elapsed += delta
  frameBudget += delta
  if frameBudget >= 0.05 then
    frameBudget = 0
    render()
  end
end

function update()
end

noctalia.state.watch("status", function(value)
  if type(value) ~= "table" then
    return
  end
  if state.conversation_id ~= value.conversation_id or state.conversation_message_count ~= value.conversation_message_count then copyStatus = {} end
  state = value
  local signature = noctalia.json.encode(state.history or {}) or ""
  if signature ~= lastConversation then
    lastConversation = signature
    scrollRevision += 1
  end
  if open then
    panel.setNeedsFrameTick(Jarvis.active(state))
    render()
  end
end)

noctalia.setUpdateInterval(60000)

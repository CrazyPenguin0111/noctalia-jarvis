local Jarvis = {}

Jarvis.colors = {
  background = "#07131eef",
  panel = "#0b1e2c",
  line = "#234858",
  cyan = "#68e9ff",
  blue = "#4b9dff",
  text = "#e3f6ff",
  muted = "#8caab9",
  amber = "#ffcc7b",
  red = "#ff8e9d",
}

Jarvis.initial = {
  phase = "idle",
  title = "Awaiting connection",
  transcript = "",
  reply = "",
  error = "",
  level = 0,
  voice_enabled = true,
  wake_enabled = false,
  wake_listening = false,
  wake_sensitivity = 50,
  preferred_name = "",
  provider_id = "openai",
  provider = "ChatGPT · Codex",
  accounts = {},
  model = "",
  models = {},
  auth_notice = "",
  history = {},
  conversations = {},
  conversation_id = "",
  conversation_message_count = 0,
  usage = {},
  system_access_enabled = false,
  system_access_mode = "approve",
  radio_playing = false,
  messaging = { accounts = {}, chats = {}, chat_account_id = "", busy = false, error = "", notice = "" },
}

local activePhases = {
  listening = true,
  transcribing = true,
  thinking = true,
  working = true,
  speaking = true,
}

local phaseLabels = {
  idle = "SYSTEM READY",
  listening = "LISTENING",
  transcribing = "DECODING VOICE",
  thinking = "THINKING",
  confirming = "AWAITING APPROVAL",
  working = "EXECUTING",
  speaking = "TRANSMITTING",
  error = "ATTENTION REQUIRED",
}

function Jarvis.active(state)
  return activePhases[state.phase] == true
end

function Jarvis.accent(state)
  if state.phase == "error" then
    return Jarvis.colors.red
  end
  if state.phase == "confirming" then
    return Jarvis.colors.amber
  end
  return Jarvis.colors.cyan
end

function Jarvis.phaseLabel(state)
  if state.phase == "idle" and state.wake_enabled then
    return state.wake_listening and "SAY HEY JARVIS" or "CONNECTING MIC"
  end
  return phaseLabels[state.phase] or "CONNECTING"
end

function Jarvis.send(action, text)
  noctalia.state.set("command", {
    action = action,
    text = text or "",
    nonce = noctalia.nowMs(),
  })
end

function Jarvis.openChat()
  noctalia.togglePanel("eugene/jarvis:chat")
end

function Jarvis.openSettings()
  noctalia.togglePanel("eugene/jarvis:settings")
end

function Jarvis.openMessaging()
  noctalia.togglePanel("eugene/jarvis:messaging")
end

function Jarvis.openHistory()
  noctalia.togglePanel("eugene/jarvis:history")
end

function Jarvis.openConversation(identifier)
  Jarvis.send("open-conversation", identifier)
  Jarvis.openChat()
end

function Jarvis.providerName(identifier)
  local names = { openai = "OpenAI", google = "Google", claude = "Anthropic" }
  return names[identifier] or "AI"
end

function Jarvis.conversationRows(state, width, limit)
  local rows = {}
  local conversations = type(state.conversations) == "table" and state.conversations or {}
  local enabled = not Jarvis.active(state) and state.phase ~= "confirming"
  for index, conversation in ipairs(conversations) do
    if index > (limit or 50) then
      break
    end
    if type(conversation) == "table" and type(conversation.id) == "string" then
      local identifier = conversation.id
      local provider = conversation.provider_id or conversation.provider
      local active = conversation.active == true or identifier == state.conversation_id or identifier == state.active_conversation
      local timestamp = tonumber(conversation.updated_at)
      local date = timestamp and noctalia.formatTime("%b %d · %H:%M", timestamp) or "Saved locally"
      table.insert(rows, ui.column({
        key = "archive-" .. identifier,
        gap = 6,
        padding = 12,
        fill = active and "#10303f" or "#091c28",
        border = active and "#43899c" or "#21424f",
        radius = 3,
        onClick = function() if enabled then Jarvis.openConversation(identifier) end end,
      }, {
        ui.row({ gap = 8, align = "center" }, {
          ui.glyph({ name = active and "message-circle-2" or "message-circle", size = 16, color = Jarvis.colors.cyan }),
          ui.label({ text = conversation.title or "Untitled conversation", fontSize = 13, maxWidth = width - 60, maxLines = 2, color = Jarvis.colors.text, flexGrow = 1 }),
        }),
        ui.label({ text = Jarvis.providerName(provider) .. " · " .. tostring(conversation.message_count or 0) .. " messages" .. (active and " · CURRENT" or ""), fontSize = 10, maxWidth = width - 24, maxLines = 1, color = Jarvis.colors.cyan }),
        ui.label({ text = date, fontSize = 10, color = Jarvis.colors.muted }),
      }))
    end
  end
  if #rows == 0 then
    table.insert(rows, ui.column({ key = "empty-archive", gap = 12, padding = 16 }, {
      ui.glyph({ name = "messages", size = 30, color = Jarvis.colors.cyan }),
      ui.label({ text = "Your conversations, kept locally.", fontSize = 14, maxWidth = width - 32, color = Jarvis.colors.text }),
      ui.label({ text = "Start a chat to build your history. Select a saved conversation to continue it.", fontSize = 12, maxWidth = width - 32, color = Jarvis.colors.muted }),
    }))
  end
  return rows
end

function Jarvis.listen(state)
  if state.phase == "listening" then
    Jarvis.send("stop")
  elseif Jarvis.active(state) then
    Jarvis.send("cancel")
  else
    Jarvis.send("listen")
  end
end

function Jarvis.listenLabel(state)
  if state.phase == "listening" then
    return "Finish recording"
  end
  if Jarvis.active(state) then
    return "Cancel"
  end
  return "Talk to J.A.R.V.I.S"
end

function Jarvis.listenGlyph(state)
  if state.phase == "listening" then
    return "player-stop"
  end
  if Jarvis.active(state) then
    return "x"
  end
  return "microphone"
end

function Jarvis.summary(state)
  if state.phase == "confirming" and type(state.pending) == "table" then
    return state.pending.label or "Approve this desktop action?"
  end
  if state.error and state.error ~= "" then
    return state.error
  end
  if state.phase == "listening" then
    return "I'm listening. Click finish when you're done."
  end
  if state.reply and state.reply ~= "" then
    return state.reply
  end
  if state.transcript and state.transcript ~= "" then
    return state.transcript
  end
  if state.wake_enabled then
    return "Say “Hey Jarvis” followed by your question."
  end
  return "Ask a question. Open an app. Make yourself at home."
end

function Jarvis.reactor(state, elapsed, size, ambient)
  local accent = Jarvis.accent(state)
  local active = Jarvis.active(state)
  local moving = active or ambient == true
  local level = math.clamp(tonumber(state.level) or 0, 0, 1)
  local speed = active and (state.phase == "thinking" and 48 or 28) or 3
  local angle = moving and elapsed * speed or 32
  local glow = active and (0.72 + 0.18 * math.sin(elapsed * 3.4) + level * 0.1) or (ambient and (0.7 + 0.1 * math.sin(elapsed * 1.2)) or 0.8)
  local transparent = "#00000000"
  local edgeScale = 0.55
  local edgeThickness = size * 0.012
  local haloThickness = size * 0.024
  local haloScale = edgeScale * (size - edgeThickness) / (size - haloThickness)
  return ui.row({
    key = "reactor",
    width = size,
    height = size,
    gap = -size,
    align = "center",
  }, {
    ui.image({
      key = "reactor-glass",
      path = "assets/reactor-base-aligned.svg",
      width = size,
      height = size,
      fit = "contain",
    }),
    ui.image({
      key = "reactor-rotor",
      path = "assets/reactor-rotor.svg",
      width = size,
      height = size,
      rotation = angle,
      fit = "contain",
    }),
    ui.image({
      key = "reactor-ticks",
      path = "assets/reactor-sectors.svg",
      width = size,
      height = size,
      rotation = -angle * 0.65,
      fit = "contain",
    }),
    ui.ring({
      key = "core-light",
      width = size,
      height = size,
      progress = 1,
      thickness = haloThickness,
      fill = "#75eaff40",
      track = transparent,
      scale = haloScale,
      opacity = glow,
    }),
    ui.ring({
      key = "core-edge",
      width = size,
      height = size,
      progress = 1,
      thickness = edgeThickness,
      fill = accent,
      track = transparent,
      scale = edgeScale,
      opacity = 0.8 + glow * 0.2,
    }),
    ui.column({
      key = "core-label",
      width = size,
      height = size,
      align = "center",
      justify = "center",
    }, {
      ui.label({ text = "JARVIS", fontSize = size * 0.105, fontWeight = "heavy", fontFamily = "DejaVu Sans", color = "#edffff" }),
    }),
  })
end

function Jarvis.waveform(state, elapsed, width, height)
  local active = Jarvis.active(state)
  local level = math.clamp(tonumber(state.level) or 0, 0, 1)
  local amplitude = 0.025
  if state.phase == "listening" then
    amplitude = 0.025 + level * 0.42
  elseif active then
    amplitude = 0.12 + 0.07 * math.sin(elapsed * 2)
  end
  local values = {}
  for index = 1, 49 do
    local envelope = math.sin((index - 1) / 48 * math.pi)
    local wave = math.sin(index * 0.72 + elapsed * 7) * math.cos(index * 0.21 - elapsed * 2)
    table.insert(values, math.clamp(0.5 + wave * envelope * amplitude, 0, 1))
  end
  return ui.graph({
    key = "signal",
    values = values,
    color = Jarvis.accent(state),
    lineWidth = 1.6,
    fillOpacity = 0.08,
    width = width,
    height = height,
  })
end

function Jarvis.approval(state)
  return ui.row({ key = "approval-actions", gap = 8 }, {
    ui.button({
      text = type(state.pending) == "table" and state.pending.type == "message" and "Approve and send" or "Approve action",
      glyph = "check",
      variant = "primary",
      flexGrow = 1,
      onClick = function() Jarvis.send("approve", type(state.pending) == "table" and state.pending.approval_id or "") end,
    }),
    ui.button({
      text = "Reject",
      glyph = "x",
      variant = "outline",
      onClick = function() Jarvis.send("reject") end,
    }),
  })
end

return Jarvis

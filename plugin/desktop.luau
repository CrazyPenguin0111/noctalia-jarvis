local Jarvis = require("./common.luau")
local state = noctalia.state.get("status") or Jarvis.initial
local elapsed = 0
local frameBudget = 0

local function render()
  local accent = Jarvis.accent(state)
  local actions
  if state.phase == "confirming" then
    actions = Jarvis.approval(state)
  else
    actions = ui.button({
      key = "listen",
      text = Jarvis.listenLabel(state),
      glyph = Jarvis.listenGlyph(state),
      variant = "primary",
      height = 38,
      onClick = function() Jarvis.listen(state) end,
    })
  end
  desktopWidget.render(ui.column({
    key = "jarvis-desktop",
    width = 360,
    height = 440,
    padding = 18,
    gap = 8,
    fill = Jarvis.colors.background,
    border = "#37667b",
    borderWidth = 1,
    radius = 24,
  }, {
    ui.row({ key = "header", align = "center", gap = 8 }, {
      ui.box({ width = 5, height = 5, radius = 3, fill = accent }),
      ui.label({ text = "J.A.R.V.I.S", fontSize = 18, fontWeight = "bold", color = Jarvis.colors.text }),
      ui.spacer({ flexGrow = 1 }),
      ui.label({ text = "PERSONAL AI", fontSize = 9, color = Jarvis.colors.muted }),
    }),
    ui.separator({ thickness = 1, spacing = 0, color = "#254554" }),
    ui.column({ key = "reactor-area", height = 168, align = "center", justify = "center" }, {
      Jarvis.reactor(state, elapsed, 160),
    }),
    ui.label({
      key = "phase",
      text = Jarvis.phaseLabel(state),
      fontSize = 10,
      fontWeight = "bold",
      textAlign = "center",
      color = accent,
    }),
    Jarvis.waveform(state, elapsed, 324, 24),
    ui.label({
      key = "summary",
      text = Jarvis.summary(state),
      fontSize = 12,
      color = Jarvis.colors.text,
      maxWidth = 324,
      maxLines = 2,
      height = 36,
      textAlign = "center",
    }),
    ui.spacer({ flexGrow = 1 }),
    actions,
    ui.row({ key = "footer", align = "center", gap = 8 }, {
      ui.button({
        key = "chat",
        text = "Open chat",
        glyph = "message-circle",
        variant = "ghost",
        controlSize = "sm",
        onClick = Jarvis.openChat,
      }),
      ui.spacer({ flexGrow = 1 }),
      ui.button({
        key = "voice",
        glyph = state.voice_enabled == false and "volume-off" or "volume",
        text = state.voice_enabled == false and "Muted" or "Voice",
        variant = "ghost",
        controlSize = "sm",
        onClick = function() Jarvis.send("toggle-voice") end,
      }),
    }),
  }))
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
  if type(value) == "table" then
    state = value
    desktopWidget.setNeedsFrameTick(Jarvis.active(state))
    render()
  end
end)

desktopWidget.setNeedsFrameTick(Jarvis.active(state))
noctalia.setUpdateInterval(60000)
render()

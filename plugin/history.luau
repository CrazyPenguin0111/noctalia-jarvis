local Jarvis = require("./common.luau")
local state = noctalia.state.get("status") or Jarvis.initial
local open = false

local function render()
  if not open then return end
  panel.render(ui.column({ key = "conversation-history", gap = 14, padding = 16, flexGrow = 1, fill = Jarvis.colors.background, radius = 12 }, {
    ui.row({ gap = 10, align = "center" }, {
      ui.glyph({ name = "history", size = 24, color = Jarvis.colors.cyan }),
      ui.label({ text = "Conversations", fontSize = 22, fontWeight = "bold", color = Jarvis.colors.text, flexGrow = 1 }),
      ui.button({ glyph = "x", tooltip = "Close", controlSize = "sm", variant = "ghost", onClick = function() panel.close() end }),
    }),
    ui.label({ text = "Stored locally. Opening a conversation restores its provider and model; it does not send a request.", fontSize = 12, maxWidth = 472, color = Jarvis.colors.muted }),
    ui.scroll({ key = "saved-conversations", flexGrow = 1, gap = 10 }, Jarvis.conversationRows(state, 472)),
    ui.row({ gap = 8, align = "center" }, {
      ui.button({ text = "Back to Chat", glyph = "arrow-left", variant = "ghost", controlSize = "sm", onClick = Jarvis.openChat }),
      ui.spacer({ flexGrow = 1 }),
      ui.button({ text = "New conversation", glyph = "plus", variant = "primary", controlSize = "sm", enabled = not Jarvis.active(state) and state.phase ~= "confirming", onClick = function() Jarvis.send("new-chat"); Jarvis.openChat() end }),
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
  if type(value) == "table" then state = value; render() end
end)
noctalia.setUpdateInterval(60000)

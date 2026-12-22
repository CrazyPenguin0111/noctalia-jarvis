local Jarvis = require("./common.luau")
local state = noctalia.state.get("status") or Jarvis.initial

local function render()
  barWidget.render(ui.row({ gap = 5, align = "center" }, {
    ui.glyph({ name = Jarvis.active(state) and "activity" or "cpu", size = 16, color = Jarvis.accent(state) }),
    ui.label({ text = "J.A.R.V.I.S", fontSize = 12 }),
  }))
end

function onClick()
  Jarvis.openChat()
end

function onRightClick()
  Jarvis.listen(state)
end

function update()
end

noctalia.state.watch("status", function(value)
  if type(value) == "table" then
    state = value
    render()
  end
end)

render()

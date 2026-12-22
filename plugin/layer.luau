local Jarvis = require("./common.luau")
local state = noctalia.state.get("status") or Jarvis.initial
local iconSize = math.clamp(tonumber(noctalia.getConfig("icon_size")) or 320, 120, 480)
local layout = noctalia.state.get("dashboard-layout")
if type(layout) == "table" and type(layout.iconSize) == "number" then iconSize = layout.iconSize end
local elapsed = 0
local frameBudget = 0

local function render()
  layer.render(ui.column({
    key = "jarvis-icon",
    width = iconSize,
    height = iconSize,
    align = "center",
    justify = "center",
    onClick = Jarvis.openChat,
  }, {
    Jarvis.reactor(state, elapsed, iconSize - 4, true),
  }))
end

function onFrameTick(deltaMs)
  local delta = math.min(tonumber(deltaMs) or 0, 200) / 1000
  elapsed += delta
  frameBudget += delta
  if frameBudget >= (Jarvis.active(state) and 0.05 or 0.1) then
    frameBudget = 0
    render()
  end
end

function update()
end

noctalia.state.watch("status", function(value)
  if type(value) == "table" then
    state = value
    render()
  end
end)

noctalia.state.watch("dashboard-layout", function(value)
  if type(value) == "table" and type(value.iconSize) == "number" then
    iconSize = value.iconSize
    render()
  end
end)

layer.setNeedsFrameTick(true)
noctalia.setUpdateInterval(60000)
render()

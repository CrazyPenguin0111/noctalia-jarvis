local Globe = require("./globe.luau")
local layout = noctalia.state.get("dashboard-layout") or { globeWidth = 620, globeHeight = 390 }
local view = nil

local function render()
  if view then layer.render(view.render(layout.radioWidth or layout.globeWidth, layout.radioHeight or layout.globeHeight)) end
end

function onJarvisGlobePointerLeave()
  if view and view.pointerLeave then view.pointerLeave() end
end

view = Globe.create({ onChange = render, onPointerLeave = "onJarvisGlobePointerLeave" })

local function setVisible(value)
  view.setVisible(value == true)
  layer.setNeedsFrameTick(value == true)
end

function update()
  view.update()
  render()
end

function onFrameTick(deltaMs)
  view.tick(deltaMs)
end

function onExit(signal, reason)
  view.close()
end

noctalia.state.watch("dashboard-layout", function(value)
  if type(value) == "table" then layout = value; render() end
end)
noctalia.state.watch("globe-visible", setVisible)
setVisible(noctalia.state.get("globe-visible"))
noctalia.setUpdateInterval(3000)
update()

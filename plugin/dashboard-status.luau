local view = require("./dashboard.luau").create("status")

function update()
  view.update()
end

function onFrameTick(deltaMs)
  view.onFrameTick(deltaMs)
end

function onExit(signal, reason)
  if view.close then view.close() end
end

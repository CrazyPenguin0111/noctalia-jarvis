local view = require("./dashboard.luau").create("controls")

function update()
  view.update()
end

function onExit(signal, reason)
  if view.close then view.close() end
end

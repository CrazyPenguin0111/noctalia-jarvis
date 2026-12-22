local view = require("./dashboard.luau").create("history")

function update()
  view.update()
end

function onExit(signal, reason)
  if view.close then view.close() end
end

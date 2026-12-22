local Jarvis = require("./common.luau")
local Layout = require("./layout.luau")
local statusPath = noctalia.expandPath("~/.local/state/noctalia-jarvis/status.json")
local backendPath = noctalia.pluginDir() .. "/backend.py"
local lastRaw = nil
local reading = false
local missingReads = 0
local foreground = nil
local statusRevision = 0
local widgetShown = noctalia.state.get("widget-shown") ~= false
local dashboardLayers = { "dashboard-backdrop", "dashboard-header", "dashboard-greeting", "dashboard-history", "dashboard-status", "dashboard-controls", "dashboard-globe" }
local allowedActions = {
  status = true,
  listen = true,
  stop = true,
  cancel = true,
  clear = true,
  ["toggle-voice"] = true,
  ["toggle-wake"] = true,
  approve = true,
  reject = true,
  ask = true,
  accounts = true,
  ["set-provider"] = true,
  ["set-model"] = true,
  ["set-wake-sensitivity"] = true,
  ["set-preferred-name"] = true,
  ["set-system-access"] = true,
  login = true,
  ["new-chat"] = true,
  ["open-conversation"] = true,
  ["messaging-connect"] = true,
  ["messaging-refresh"] = true,
  ["messaging-chats"] = true,
  ["messaging-prepare"] = true,
}

local function syncDashboard()
  local enabled = widgetShown and noctalia.getConfig("dashboard_visible") ~= false and noctalia.getConfig("appearance") ~= "icon"
  noctalia.state.set("dashboard-visible", enabled)
  local outputWidth = 1920
  local outputHeight = 1080
  local focused = noctalia.focusedOutputName()
  local outputs = noctalia.outputs()
  local selectedOutput = outputs[1]
  for _, output in ipairs(outputs) do
    if output.name == focused then
      selectedOutput = output
      break
    end
  end
  if selectedOutput then
    outputWidth = selectedOutput.width
    outputHeight = selectedOutput.height
  end
  local layout = Layout.compute(outputWidth, outputHeight, noctalia.getConfig("icon_size"), enabled)
  noctalia.state.set("dashboard-layout", layout)
  noctalia.state.set("globe-visible", enabled)
  for identifier, bounds in pairs(layout.surfaces) do
    noctalia.layer.configure(identifier, {
      output = selectedOutput and selectedOutput.name or nil,
      layer = identifier == "hud" and foreground and "top" or "bottom",
      anchors = { "top", "left" },
      width = bounds.width,
      height = bounds.height,
      margins = { left = bounds.x, top = bounds.y },
      exclusiveZone = -1,
      keyboard = "none",
      clickThrough = identifier == "dashboard-backdrop",
    })
  end
  for _, identifier in ipairs(dashboardLayers) do
    if enabled then
      noctalia.layer.show(identifier)
    else
      noctalia.layer.hide(identifier)
    end
  end
  if widgetShown then noctalia.layer.show("hud") else noctalia.layer.hide("hud") end
end

local function publish(state)
  if type(state) ~= "table" or type(state.phase) ~= "string" then
    return
  end
  local shouldForeground = Jarvis.active(state) or state.phase == "confirming"
  if shouldForeground ~= foreground then
    foreground = shouldForeground
    noctalia.layer.configure("hud", { layer = foreground and "top" or "bottom" })
  end
  statusRevision += 1
  noctalia.state.set("status", state)
end

local function reportError(message)
  local previous = noctalia.state.get("status") or Jarvis.initial
  local state = {}
  for key, value in pairs(previous) do state[key] = value end
  state.phase = "error"
  state.title = "Connection needs attention"
  state.error = message
  lastRaw = nil
  publish(state)
  noctalia.notifyError("J.A.R.V.I.S", message)
end

local function request(command)
  if type(command) ~= "table" or allowedActions[command.action] ~= true then
    return
  end
  if command.action == "new-chat" or command.action == "open-conversation" then
    local current = noctalia.state.get("status")
    if type(current) ~= "table" or type(current.conversations) ~= "table" then
      return
    end
  end
  local arguments = { "python3", backendPath, "request", command.action }
  if command.action == "ask" then
    if type(command.text) ~= "string" or command.text:match("^%s*$") then
      return
    end
    table.insert(arguments, command.text)
  elseif command.action == "set-model" then
    if type(command.text) ~= "string" or #command.text > 120 or (command.text ~= "" and not command.text:match("^[%w._:/%-]+$")) then
      reportError("Model IDs may contain only letters, digits, dots, underscores, colons, slashes and hyphens, up to 120 characters.")
      return
    end
    table.insert(arguments, command.text)
  elseif command.action == "set-wake-sensitivity" then
    if type(command.text) ~= "string" or not command.text:match("^%d%d?%d?$") or tonumber(command.text) > 100 then return end
    table.insert(arguments, command.text)
  elseif command.action == "set-preferred-name" then
    if type(command.text) ~= "string" or #command.text > 240 or command.text:match("%c") then
      reportError("Use a single-line preferred name, up to 60 characters, or leave it blank.")
      return
    end
    table.insert(arguments, command.text)
  elseif command.action == "open-conversation" then
    if type(command.text) ~= "string" or #command.text ~= 12 or not command.text:match("^[0-9a-f]+$") then
      return
    end
    table.insert(arguments, command.text)
  elseif command.action == "approve" then
    if type(command.text) == "string" and command.text ~= "" then
      if #command.text ~= 32 or not command.text:match("^[0-9a-f]+$") then return end
      table.insert(arguments, command.text)
    end
  elseif command.action == "set-system-access" then
    if command.text ~= "off" and command.text ~= "approve" and command.text ~= "sudo" then return end
    table.insert(arguments, command.text)
  elseif command.action == "messaging-connect" then
    if command.text ~= "gmail" and command.text ~= "outlook" and command.text ~= "teams" and command.text ~= "beeper" then return end
    table.insert(arguments, command.text)
  elseif command.action == "messaging-chats" or command.action == "messaging-prepare" then
    if type(command.text) ~= "string" or #command.text > 96000 then return end
    table.insert(arguments, command.text)
  elseif command.action == "set-provider" or command.action == "login" then
    if command.text ~= "openai" and command.text ~= "google" and command.text ~= "claude" then
      return
    end
    table.insert(arguments, command.text)
  end
  local requestedRevision = statusRevision
  local function requestError(message)
    if requestedRevision == statusRevision then reportError(message) end
  end
  local launched = noctalia.runAsync(arguments, function(result)
    local decoded = noctalia.json.decode(result.stdout or "")
    if type(decoded) == "table" and type(decoded.request_error) == "string" then
      requestError(decoded.request_error)
      return
    end
    if result.exitCode ~= 0 then
      local message = result.timedOut and "J.A.R.V.I.S did not respond. Check the assistant service." or result.stderr
      if not message or message == "" then
        message = "The assistant service is unavailable. Check the J.A.R.V.I.S setup instructions."
      end
      requestError(message)
      return
    end
    update()
  end)
  if not launched then
    requestError("Could not start the J.A.R.V.I.S client. Check that Python 3 is installed.")
  end
end

function update()
  if reading then
    return
  end
  reading = true
  local queued = noctalia.readFileAsync(statusPath, function(raw)
    reading = false
    if not raw then
      missingReads += 1
      if missingReads == 8 then
        reportError("The assistant service is not connected. Open the setup instructions to start it.")
      end
      return
    end
    missingReads = 0
    if raw == lastRaw then
      return
    end
    local decoded = noctalia.json.decode(raw)
    if type(decoded) == "table" and type(decoded.phase) == "string" then
      lastRaw = raw
      publish(decoded)
    end
  end)
  if not queued then
    reading = false
  end
end

function onIpc(event, payload)
  if event == "show-widget" then
    widgetShown = true
    noctalia.state.set("widget-shown", true)
    syncDashboard()
    return
  end
  if event == "hide-widget" then
    widgetShown = false
    noctalia.state.set("widget-shown", false)
    syncDashboard()
    return
  end
  request({ action = event, text = payload or "" })
end

function onOutputsChanged()
  syncDashboard()
end

noctalia.state.set("status", Jarvis.initial)
noctalia.state.watch("command", request)
noctalia.setUpdateInterval(250)
syncDashboard()
update()

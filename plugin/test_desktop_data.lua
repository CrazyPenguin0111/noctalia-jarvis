local directory = arg[0]:match("^(.*[/\\])") or "./"
local passed, failed = 0, 0

local function equal(actual, expected, label)
  assert(actual == expected, (label or "value") .. ": expected " .. tostring(expected) .. ", got " .. tostring(actual))
end

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then passed = passed + 1 else
    failed = failed + 1
    io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n")
  end
end

local function fixture(section)
  local host = { commands = {}, files = {}, changes = 0, clipboardReads = 0, time = 10000000,
    launched = true, queued = true, unit = "metric", cache = "/mock/cache", clipboard = "Synthetic private text" }
  local native = {
    nowMs = function() return host.time end,
    getenv = function(name) equal(name, "XDG_CACHE_HOME"); return host.cache end,
    expandPath = function(path) return path:gsub("^~/", "/mock/home/") end,
    getSetting = function(name) equal(name, "weather.unit"); return host.unit end,
    clipboardText = function() host.clipboardReads = host.clipboardReads + 1; return host.clipboard end,
    json = { decode = function() if host.decodeError then error("Invalid JSON") end; return host.decoded end },
    runAsync = function(arguments, callback)
      assert(type(arguments) == "table", "Commands must be fixed argv arrays, never shell strings")
      for _, argument in ipairs(arguments) do assert(type(argument) == "string") end
      table.insert(host.commands, { arguments = arguments, callback = callback })
      return host.launched
    end,
    readFileAsync = function(path, callback)
      table.insert(host.files, { path = path, callback = callback })
      return host.queued
    end,
  }
  local environment = setmetatable({ noctalia = native }, { __index = _G })
  local Data = assert(loadfile(directory .. "desktop_data.luau", "t", environment))()
  host.instance = Data.create({ section = section, onChange = function(snapshot)
    host.changes = host.changes + 1
    host.changedSnapshot = snapshot
  end })
  host.native = native
  function host.command(name)
    for _, command in ipairs(host.commands) do
      local arguments = command.arguments
      local key = arguments[1] == "nmcli" and (arguments[4] == "WIFI" and "wifi-radio" or "network")
        or arguments[1] == "bluetoothctl" and (arguments[4] == "show" and "bluetooth" or "bluetooth-devices")
        or arguments[1] == "pgrep" and "capture" or arguments[3]
      if key == name and not command.finished then return command end
    end
    error("No pending command: " .. name)
  end
  function host.complete(name, stdout, exitCode, extra)
    local command = host.command(name)
    command.finished = true
    local result = extra or {}
    result.stdout = stdout or ""
    result.exitCode = exitCode or 0
    command.callback(result)
  end
  function host.weather(decoded)
    host.decoded = decoded
    host.files[#host.files].callback("mock cached JSON")
  end
  function host.show()
    host.instance.setVisible(true)
    return host.instance.update()
  end
  return host
end

test("hidden and controls updates never read clipboard or launch polling", function()
  for _, section in ipairs({ "status", "capture", "controls" }) do
    local host = fixture(section)
    host.instance.update()
    equal(#host.commands, 0)
    equal(#host.files, 0)
    equal(host.clipboardReads, 0)
    equal(host.instance.action("clipboard-reveal"), false)
  end
  local host = fixture("controls")
  host.show()
  for iteration = 1, 10 do host.time = host.time + 10000; host.instance.update() end
  equal(#host.commands, 0)
  equal(#host.files, 0)
  equal(host.clipboardReads, 0)
end)

test("visible status polling uses only fixed read-only commands", function()
  local host = fixture("status")
  host.show()
  equal(#host.commands, 3)
  equal(#host.files, 1)
  equal(host.files[1].path, "/mock/cache/noctalia/weather.json")
  local expected = {
    network = "nmcli|-t|-f|DEVICE,TYPE,STATE,CONNECTION|device|status",
    ["wifi-radio"] = "nmcli|-t|-f|WIFI|general",
    bluetooth = "bluetoothctl|--timeout|2|show",
  }
  for name, arguments in pairs(expected) do equal(table.concat(host.command(name).arguments, "|"), arguments) end
  host.instance.update()
  equal(#host.commands, 3)
  equal(#host.files, 1)
  equal(host.clipboardReads, 0)
end)

test("capture section polls only the recorder and never reads other desktop data", function()
  local host = fixture("capture")
  host.show()
  equal(#host.commands, 1)
  equal(#host.files, 0)
  equal(host.clipboardReads, 0)
  equal(table.concat(host.command("capture").arguments, "|"), "pgrep|-af|--|^([^ ]*/)?(gpu-screen-recorder|com[.]dec05eba[.]gpu_screen_recorder)( |$)")
  host.complete("capture", "", 1)
  host.time = host.time + 4999
  host.instance.update()
  equal(#host.commands, 1)
  host.time = host.time + 1
  host.instance.update()
  equal(#host.commands, 2)
  local previous = host.command("capture")
  host.instance.setVisible(false)
  local changes = host.changes
  previous.callback({ exitCode = 0, stdout = "123 gpu-screen-recorder -w screen" })
  equal(host.changes, changes)
  equal(host.instance.update().capture.recording, false)
  equal(host.instance.action("weather-refresh"), false)
  equal(host.instance.action("connections-settings"), false)
  equal(host.instance.action("clipboard-reveal"), false)
end)

test("late callbacks cannot publish while hidden or after closing", function()
  local host = fixture("status")
  local snapshot = host.show()
  local previousNetwork = host.command("network")
  local previousWeather = host.files[1]
  host.instance.setVisible(false)
  local changes = host.changes
  previousNetwork.callback({ exitCode = 0, stdout = "wlan0:wifi:connected:Stale network" })
  previousWeather.callback("old cache")
  equal(host.changes, changes)
  equal(snapshot.connections.wifi.name, "Wi-Fi")
  host.instance.close()
  host.instance.setVisible(true)
  host.instance.update()
  equal(host.instance.action("screenshot-region"), false)
  equal(#host.commands, 3)
  equal(#host.files, 1)
end)

test("old generation cannot overwrite a new visible connection sample", function()
  local host = fixture("status")
  host.show()
  local old = host.command("network")
  old.finished = true
  host.instance.setVisible(false)
  host.show()
  host.complete("network", "wlan0:wifi:connected:Current network")
  old.callback({ exitCode = 0, stdout = "wlan0:wifi:connected:Old network" })
  equal(host.instance.update().connections.wifi.name, "Current network")
end)

test("cached weather converts configured units and labels stale readings", function()
  local host = fixture("status")
  host.unit = "imperial"
  host.show()
  host.weather({ snapshot = { valid = true, location_name = "Mock\0 City", fetched_at = 1000,
    current = { temperature_c = 20, apparent_temperature_c = 15, wind_speed_kmh = 16.09344, weather_code = 80 } } })
  local weather = host.instance.update().weather
  equal(weather.available, true)
  equal(weather.temperature, "68°F")
  equal(weather.location, "Mock City")
  equal(weather.condition, "Rain showers")
  assert(weather.detail:find("Feels 59°F", 1, true))
  assert(weather.detail:find("Wind 10 mph", 1, true))
  assert(weather.detail:find("Stale", 1, true))
  equal(#host.files, 1)
end)

test("missing invalid or nonfinite weather stays unavailable", function()
  for _, current in ipairs({ {}, { temperature_c = 0 / 0 }, { temperature_c = math.huge }, { temperature_c = "20" } }) do
    local host = fixture("status")
    host.show()
    host.weather({ snapshot = { valid = true, current = current } })
    local weather = host.instance.update().weather
    equal(weather.available, false)
    equal(weather.temperature, "—")
  end
  local host = fixture("status")
  host.cache = nil
  host.decodeError = true
  host.show()
  equal(host.files[1].path, "/mock/home/.cache/noctalia/weather.json")
  host.weather({})
  equal(host.instance.update().weather.available, false)
end)

test("Wi-Fi radio state wins regardless of callback order and recovers on enable", function()
  for _, radioFirst in ipairs({ true, false }) do
    local host = fixture("status")
    host.show()
    if radioFirst then host.complete("wifi-radio", "disabled\n") end
    host.complete("network", "wlan0:wifi:disconnected:--")
    if not radioFirst then host.complete("wifi-radio", "disabled\n") end
    equal(host.instance.update().connections.wifi.status, "Off")
    host.complete("bluetooth", "Powered: no")
    host.time = host.time + 10000
    host.instance.update()
    host.complete("network", "wlan0:wifi:connected:Current network")
    host.complete("wifi-radio", "enabled\n")
    equal(host.instance.update().connections.wifi.status, "connected")
  end
end)

test("escaped nmcli fields and connected-device selection remain literal", function()
  local host = fixture("status")
  host.show()
  host.complete("network", "wlan1:wifi:disconnected:--\nwlan0:wifi:connected:Cafe\\: office\\\\lab\neth0:ethernet:connected (externally):Wired\n")
  local connections = host.instance.update().connections
  equal(connections.wifi.name, "Cafe: office\\lab")
  equal(connections.wifi.detail, "wlan0")
  equal(connections.ethernet.status, "connected (externally)")
  equal(#host.commands, 3)
end)

test("stale Bluetooth device results cannot overwrite a newer powered-off sample", function()
  local host = fixture("status")
  host.show()
  host.complete("bluetooth", "Powered: yes")
  local previous = host.command("bluetooth-devices")
  host.time = host.time + 10000
  host.instance.update()
  host.complete("bluetooth", "Powered: no")
  previous.callback({ exitCode = 0, stdout = "Device AA:BB:CC:DD:EE:FF Old headset" })
  equal(host.instance.update().connections.bluetooth.status, "Off")
end)

test("failed Bluetooth output cannot claim a connected device", function()
  local host = fixture("status")
  host.show()
  host.complete("bluetooth", "Powered: yes")
  host.complete("bluetooth-devices", "Device AA:BB:CC:DD:EE:FF Stale headset", 1)
  local bluetooth = host.instance.update().connections.bluetooth
  equal(bluetooth.status, "On")
  equal(bluetooth.detail, "Connected devices unavailable")
end)

test("clipboard is revealed only by explicit controls action and bounded by characters", function()
  local host = fixture("controls")
  host.clipboard = string.rep("界", 500)
  host.show()
  equal(host.instance.action("clipboard-reveal"), true)
  equal(host.clipboardReads, 1)
  local clipboard = host.instance.update().clipboard
  equal(clipboard.revealed, true)
  equal(clipboard.available, true)
  equal(utf8.len(clipboard.text), 400)
  equal(clipboard.text:sub(-3), "…")
  equal(#host.commands, 0)
  equal(#host.files, 0)
  local status = fixture("status")
  status.show()
  equal(status.instance.action("clipboard-reveal"), false)
  equal(status.clipboardReads, 0)
end)

test("clipboard hide visibility loss and close erase preview without rereading", function()
  for _, operation in ipairs({ "hide", "visibility", "close" }) do
    local host = fixture("controls")
    host.show()
    host.instance.action("clipboard-reveal")
    if operation == "hide" then host.instance.action("clipboard-hide")
    elseif operation == "visibility" then host.instance.setVisible(false)
    else host.instance.close() end
    local clipboard = host.instance.update().clipboard
    equal(clipboard.revealed, false)
    equal(clipboard.available, false)
    equal(clipboard.text, nil)
    equal(host.clipboardReads, 1)
  end
end)

test("clipboard expires at 30 seconds and a new reveal resets expiry", function()
  local host = fixture("controls")
  host.show()
  host.instance.action("clipboard-reveal")
  host.time = host.time + 29999
  equal(host.instance.update().clipboard.revealed, true)
  host.time = host.time + 1
  equal(host.instance.update().clipboard.revealed, false)
  host.instance.action("clipboard-reveal")
  host.time = host.time + 20000
  host.instance.action("clipboard-reveal")
  host.time = host.time + 10000
  equal(host.instance.update().clipboard.revealed, true)
  equal(host.clipboardReads, 3)
end)

test("clipboard control bytes invalid UTF-8 and empty data are safe", function()
  local host = fixture("controls")
  host.show()
  host.clipboard = "Safe\0\1 text\nsecond line"
  host.instance.action("clipboard-reveal")
  equal(host.instance.update().clipboard.text, "Safe text\nsecond line")
  host.clipboard = string.char(255)
  host.instance.action("clipboard-reveal")
  equal(host.instance.update().clipboard.text, "Unsupported text")
  host.clipboard = ""
  host.instance.action("clipboard-reveal")
  equal(host.instance.update().clipboard.available, false)
  equal(host.instance.update().clipboard.text, nil)
end)

test("capture and settings actions use fixed click-only argv", function()
  local expected = {
    ["screenshot-region"] = "noctalia|msg|screenshot-region",
    ["screenshot-fullscreen"] = "noctalia|msg|screenshot-fullscreen",
    ["record-region"] = "noctalia|msg|plugin|noctalia/screen_recorder:service|all|start|region",
    ["recording-stop"] = "noctalia|msg|plugin|noctalia/screen_recorder:service|all|stop",
    ["recording-settings"] = "noctalia|msg|settings-open-plugin|noctalia/screen_recorder",
    ["weather-settings"] = "noctalia|msg|panel-open|control-center|weather",
    ["connections-settings"] = "noctalia|msg|panel-open|control-center|network",
    ["bluetooth-settings"] = "noctalia|msg|panel-open|control-center|bluetooth",
  }
  local hosts = { capture = fixture("capture"), status = fixture("status") }
  hosts.capture.show()
  hosts.status.show()
  for action, arguments in pairs(expected) do
    local section = action:match("^weather") or action:match("^connections") or action:match("^bluetooth")
    local host = section and hosts.status or hosts.capture
    local count = #host.commands
    equal(host.instance.action(action), true)
    equal(#host.commands, count + 1)
    equal(table.concat(host.commands[#host.commands].arguments, "|"), arguments)
  end
  equal(hosts.status.instance.action("screenshot-region"), false)
  equal(hosts.capture.instance.action("weather-settings"), false)
  local host = hosts.capture
  local count = #host.commands
  for _, action in ipairs({ "screenshot-region; arbitrary", "record-whole-system", "clipboard-reveal", "" }) do equal(host.instance.action(action), false) end
  equal(#host.commands, count)
  local controls = fixture("controls")
  controls.show()
  equal(controls.instance.action("screenshot-region"), false)
  equal(controls.instance.action("clipboard-history"), true)
  equal(table.concat(controls.commands[1].arguments, "|"), "noctalia|msg|panel-open|clipboard")
end)

test("duplicate actions are single-flight and native failures are visible", function()
  local host = fixture("capture")
  host.show()
  host.instance.action("screenshot-region")
  local count = #host.commands
  host.instance.action("screenshot-region")
  equal(#host.commands, count)
  host.complete("screenshot-region", "", 1)
  assert(host.instance.update().notice:find("unavailable", 1, true))
  host.instance.action("screenshot-region")
  host.complete("screenshot-region", "truncated", 0, { stdoutTruncated = true })
  assert(host.instance.update().notice:find("unavailable", 1, true))
end)

test("polling failures and recorder states do not fabricate active capture", function()
  for _, reading in ipairs({ { 1, "", false }, { 0, "123 gpu-screen-recorder -w screen", true }, { 0, "123 gpu-screen-recorder -r 30", false } }) do
    local host = fixture("capture")
    host.show()
    host.complete("capture", reading[2], reading[1])
    equal(host.instance.update().capture.recording, reading[3])
  end
  local host = fixture("status")
  host.launched = false
  host.queued = false
  host.show()
  local snapshot = host.instance.update()
  equal(snapshot.connections.wifi.status, "Unavailable")
  equal(snapshot.connections.bluetooth.status, "Unavailable")
  equal(snapshot.weather.available, false)
  equal(host.clipboardReads, 0)
  local recorder = fixture("capture")
  recorder.launched = false
  recorder.show()
  equal(recorder.instance.update().capture.recording, nil)
  assert(recorder.instance.update().capture.detail:find("unavailable", 1, true))
end)

io.write(string.format("Desktop data tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

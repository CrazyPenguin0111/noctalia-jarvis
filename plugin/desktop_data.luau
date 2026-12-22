local Data = {}

local function native(method, ...)
  if type(noctalia[method]) ~= "function" then return nil end
  local success, result = pcall(noctalia[method], ...)
  return success and result or nil
end

local function clean(value, maximum)
  if type(value) ~= "string" then return "" end
  value = value:gsub("[%z\1-\8\11\12\14-\31\127]", "")
  local success, length = pcall(utf8.len, value)
  if not success or length == nil then return "Unsupported text" end
  return length > maximum and value:sub(1, utf8.offset(value, maximum) - 1) .. "…" or value
end

local function number(value)
  return type(value) == "number" and value == value and math.abs(value) < math.huge and value or nil
end

local function fields(line)
  local result, characters = {}, {}
  local escaped = false
  for index = 1, #line do
    local character = line:sub(index, index)
    if escaped then
      table.insert(characters, character)
      escaped = false
    elseif character == "\\" then
      escaped = true
    elseif character == ":" then
      table.insert(result, table.concat(characters))
      characters = {}
    else
      table.insert(characters, character)
    end
  end
  if escaped then table.insert(characters, "\\") end
  table.insert(result, table.concat(characters))
  return result
end

local function condition(code)
  if code == 0 then return "Clear skies", "weather-sun" end
  if code == 1 then return "Mostly clear", "weather-cloud-sun" end
  if code == 2 then return "Partly cloudy", "weather-cloud-sun" end
  if code == 3 then return "Overcast", "weather-cloud" end
  if code == 45 or code == 48 then return "Fog", "weather-fog" end
  if code and code >= 51 and code <= 57 then return "Drizzle", "weather-rain" end
  if code and code >= 61 and code <= 67 then return "Rain", "weather-rain" end
  if code and code >= 71 and code <= 77 then return "Snow", "weather-snow" end
  if code and code >= 80 and code <= 82 then return "Rain showers", "weather-rain" end
  if code == 85 or code == 86 then return "Snow showers", "weather-snow" end
  if code == 95 or code == 96 or code == 99 then return "Thunderstorms", "weather-storm" end
  return "Conditions unavailable", "weather-cloud"
end

function Data.create(options)
  options = type(options) == "table" and options or {}
  local section = options.section
  local visible, closed = false, false
  local generation = 0
  local pending, last = {}, {}
  local connectionRevision = 0
  local wifiRadio = nil
  local wifiNetworkStatus = "—"
  local revealedAt = nil
  local snapshot = {
    weather = { available = false, location = "Local weather", temperature = "—", condition = "Waiting for Noctalia", detail = "Uses your existing weather location and units" },
    connections = {
      wifi = { status = "—", name = "Wi-Fi", detail = "Waiting for local status" },
      ethernet = { status = "—", name = "Ethernet", detail = "Waiting for local status" },
      bluetooth = { status = "—", name = "Bluetooth", detail = "Waiting for local status" },
    },
    capture = { detail = "Native screen recorder · start only when requested" },
    clipboard = { available = false, kind = "Private", count = 0, detail = "Hidden · reveal the current clipboard locally", revealed = false },
    notice = "",
  }
  local instance = {}

  local function now()
    return native("nowMs") or os.time() * 1000
  end

  local function changed()
    if not closed and type(options.onChange) == "function" then options.onChange(snapshot) end
  end

  local function hideClipboard()
    revealedAt = nil
    snapshot.clipboard = { available = false, kind = "Private", count = 0, detail = "Hidden · reveal the current clipboard locally", revealed = false }
  end

  local function run(key, arguments, callback)
    if pending[key] then return end
    local token = generation
    pending[key] = token
    local function complete(result)
      if pending[key] == token then pending[key] = nil end
      if closed or not visible or generation ~= token then return end
      local valid = type(result) == "table" and result.timedOut ~= true and result.stdoutTruncated ~= true
      callback(valid and result or { exitCode = -1, stdout = "" })
      changed()
    end
    local success, launched = pcall(noctalia.runAsync, arguments, complete)
    if not success or not launched then complete({ exitCode = -1, stdout = "" }) end
  end

  local function due(key, interval)
    local moment = now()
    if pending[key] or (last[key] and moment - last[key] < interval) then return false end
    last[key] = moment
    return true
  end

  local function weather()
    local token = generation
    pending.weather = token
    local cache = native("getenv", "XDG_CACHE_HOME")
    if type(cache) ~= "string" or cache == "" then cache = "~/.cache" end
    local path = native("expandPath", cache .. "/noctalia/weather.json") or cache .. "/noctalia/weather.json"
    local function complete(raw)
      if pending.weather == token then pending.weather = nil end
      if closed or not visible or token ~= generation then return end
      local success, decoded = pcall(noctalia.json.decode, type(raw) == "string" and raw or "")
      local currentWeather = success and type(decoded) == "table" and decoded.snapshot or nil
      local current = type(currentWeather) == "table" and currentWeather.current or nil
      if type(current) ~= "table" or currentWeather.valid ~= true or not number(current.temperature_c) then
        snapshot.weather = { available = false, location = "Local weather", temperature = "—", condition = "No cached weather", detail = "Open Weather to configure Noctalia's location", icon = "weather-cloud" }
      else
        local imperial = native("getSetting", "weather.unit") == "imperial"
        local temperature = imperial and current.temperature_c * 1.8 + 32 or current.temperature_c
        local description, glyph = condition(number(current.weather_code))
        local details = {}
        if number(current.apparent_temperature_c) then
          table.insert(details, string.format("Feels %.0f°%s", imperial and current.apparent_temperature_c * 1.8 + 32 or current.apparent_temperature_c, imperial and "F" or "C"))
        end
        if number(current.wind_speed_kmh) then
          table.insert(details, string.format("Wind %.0f %s", imperial and current.wind_speed_kmh / 1.609344 or current.wind_speed_kmh, imperial and "mph" or "km/h"))
        end
        local fetched = number(currentWeather.fetched_at)
        local minutes = fetched and math.max(0, math.floor((now() / 1000 - fetched) / 60)) or nil
        table.insert(details, minutes and ((minutes > 120 and "Stale · " or "") .. tostring(minutes) .. "m ago") or "Cache age unknown")
        snapshot.weather = {
          available = true,
          location = clean(currentWeather.location_name or "Local weather", 80),
          temperature = string.format("%.0f°%s", temperature, imperial and "F" or "C"),
          condition = description,
          detail = clean(table.concat(details, " · "), 120),
          icon = glyph,
        }
      end
      changed()
    end
    local success, queued = pcall(noctalia.readFileAsync, path, complete)
    if not success or not queued then complete(nil) end
  end

  local function connections()
    connectionRevision = connectionRevision + 1
    local revision = connectionRevision
    run("network", { "nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status" }, function(result)
      if revision ~= connectionRevision then return end
      local rows = { wifi = {}, ethernet = {} }
      for line in (result.stdout or ""):gmatch("[^\r\n]+") do
        local values = fields(line)
        if rows[values[2]] then table.insert(rows[values[2]], values) end
      end
      for _, kind in ipairs({ "wifi", "ethernet" }) do
        local selected = rows[kind][1]
        for _, device in ipairs(rows[kind]) do
          if device[3] == "connected" or device[3] == "connected (externally)" then selected = device; break end
        end
        local reading = snapshot.connections[kind]
        reading.status = result.exitCode ~= 0 and "Unavailable" or not selected and "Not present" or clean(selected[3], 100)
        if kind == "wifi" then
          wifiNetworkStatus = reading.status
          if wifiRadio == false then reading.status = "Off" end
        end
        reading.name = selected and clean(selected[4] ~= "" and selected[4] ~= "--" and selected[4] or selected[1], 100) or (kind == "wifi" and "Wi-Fi" or "Ethernet")
        reading.detail = selected and clean(selected[1], 100) or "No local interface reported"
      end
    end)
    run("wifi-radio", { "nmcli", "-t", "-f", "WIFI", "general" }, function(result)
      if revision ~= connectionRevision then return end
      wifiRadio = nil
      if result.exitCode == 0 then
        if (result.stdout or ""):match("^disabled") then wifiRadio = false
        elseif (result.stdout or ""):match("^enabled") then wifiRadio = true end
      end
      snapshot.connections.wifi.status = wifiRadio == false and "Off" or wifiNetworkStatus
    end)
    run("bluetooth", { "bluetoothctl", "--timeout", "2", "show" }, function(result)
      if revision ~= connectionRevision then return end
      local output = result.stdout or ""
      snapshot.connections.bluetooth = {
        status = result.exitCode ~= 0 and "Unavailable" or output:match("Powered:%s+yes") and "On" or output:match("Powered:%s+no") and "Off" or "Not present",
        name = "Bluetooth",
        detail = "No connected devices reported",
      }
      if snapshot.connections.bluetooth.status == "On" then
        run("bluetooth-devices", { "bluetoothctl", "--timeout", "2", "devices", "Connected" }, function(devices)
          if revision ~= connectionRevision then return end
          local names = {}
          if devices.exitCode == 0 then
            for line in (devices.stdout or ""):gmatch("[^\r\n]+") do
              local name = line:match("^Device [%x:]+ (.+)$")
              if name then table.insert(names, clean(name, 100)) end
            end
          end
          snapshot.connections.bluetooth.detail = devices.exitCode ~= 0 and "Connected devices unavailable" or #names == 0 and "No connected devices" or clean(table.concat(names, ", "), 100)
          if #names > 0 then snapshot.connections.bluetooth.status = tostring(#names) .. " connected" end
        end)
      end
    end)
  end

  local function capture()
    run("capture", { "pgrep", "-af", "--", "^([^ ]*/)?(gpu-screen-recorder|com[.]dec05eba[.]gpu_screen_recorder)( |$)" }, function(result)
      if result.exitCode ~= 0 and result.exitCode ~= 1 then
        snapshot.capture = { detail = "Recorder status unavailable · use native indicator" }
      else
        local active = result.exitCode == 0
        local replay = active and (result.stdout or ""):find(" -r ", 1, true) ~= nil
        snapshot.capture = { recording = active and not replay, detail = replay and "Replay buffer running" or active and "Recorder process active" or "Recorder idle · captures stay on this computer" }
      end
    end)
  end

  function instance.setVisible(value)
    if closed then return end
    value = value == true
    if value == visible then return end
    visible = value
    generation = generation + 1
    pending, last = {}, {}
    if not visible then hideClipboard(); changed() end
  end

  function instance.update()
    if closed or not visible then return snapshot end
    if revealedAt and now() - revealedAt >= 30000 then hideClipboard(); changed() end
    if section == "status" then
      if due("weather", 60000) then weather() end
      if due("connections", 10000) then connections() end
    elseif section == "capture" then
      if due("capture", 5000) then capture() end
    end
    return snapshot
  end

  function instance.action(name)
    if closed or not visible then return false end
    if section == "controls" and name == "clipboard-reveal" then
      local content = native("clipboardText")
      local available = type(content) == "string" and content ~= ""
      snapshot.clipboard = { available = available, kind = available and "Text" or "Empty / non-text", count = available and #content or 0, detail = available and "Local preview · hides automatically after 30 seconds" or "The current clipboard has no readable text", text = available and clean(content, 400) or nil, revealed = true }
      revealedAt = now()
      changed()
      return true
    elseif section == "controls" and name == "clipboard-hide" then
      hideClipboard(); changed(); return true
    elseif section == "status" and name == "weather-refresh" then
      last.weather = nil
      instance.update()
      return true
    end
    local actions = section == "status" and {
      ["weather-settings"] = { "noctalia", "msg", "panel-open", "control-center", "weather" },
      ["connections-settings"] = { "noctalia", "msg", "panel-open", "control-center", "network" },
      ["bluetooth-settings"] = { "noctalia", "msg", "panel-open", "control-center", "bluetooth" },
    } or section == "capture" and {
      ["screenshot-region"] = { "noctalia", "msg", "screenshot-region" },
      ["screenshot-fullscreen"] = { "noctalia", "msg", "screenshot-fullscreen" },
      ["record-region"] = { "noctalia", "msg", "plugin", "noctalia/screen_recorder:service", "all", "start", "region" },
      ["recording-stop"] = { "noctalia", "msg", "plugin", "noctalia/screen_recorder:service", "all", "stop" },
      ["recording-settings"] = { "noctalia", "msg", "settings-open-plugin", "noctalia/screen_recorder" },
    } or section == "controls" and {
      ["clipboard-history"] = { "noctalia", "msg", "panel-open", "clipboard" },
    } or {}
    if not actions[name] then return false end
    snapshot.notice = ""
    run("action-" .. name, actions[name], function(result)
      snapshot.notice = result.exitCode == 0 and "" or "Native action unavailable. Check Noctalia's settings."
      if name == "record-region" or name == "recording-stop" then last.capture = nil end
    end)
    return true
  end

  function instance.close()
    instance.setVisible(false)
    closed = true
    hideClipboard()
  end

  return instance
end

return Data

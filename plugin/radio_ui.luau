local Radio = {}

function Radio.create(options)
  options = type(options) == "table" and options or {}
  local snapshot = {
    stations = {}, country = "US", loading = false, error = "", station_message = "Choose a country to load stations.", pending_station_id = "",
    status = { state = "stopped", station_id = "", name = "Choose a country, then a station", country = "", volume = 40 },
  }
  local visible, closed = false, false
  local statusPending, requestPending = false, false
  local activeControl, queuedControl = nil, nil
  local countryRequest = 0
  local visibilityRevision, statusRevision = 0, 0
  local directoryError, controlError = "", ""
  local lastStatus = -math.huge
  local instance = {}
  local backend = noctalia.pluginDir() .. "/radio.py"

  local function changed()
    snapshot.error = directoryError ~= "" and directoryError or controlError
    if not closed and visible and type(options.onChange) == "function" then options.onChange(snapshot) end
  end

  local function resultValue(result)
    if type(result) ~= "table" or result.exitCode ~= 0 or result.timedOut or result.stdoutTruncated then return nil end
    local success, value = pcall(noctalia.json.decode, result.stdout or "")
    return success and type(value) == "table" and value or nil
  end

  local function updateStatus(value)
    local status = type(value) == "table" and value.status or nil
    if type(status) ~= "table" then return false end
    local states = { stopped = true, loading = true, playing = true, paused = true, error = true }
    if not states[status.state] or type(status.name) ~= "string" or type(status.volume) ~= "number"
      or status.volume ~= status.volume or status.volume < 0 or status.volume > 100 then return false end
    snapshot.status = status
    return true
  end

  local function stationIdentifier(identifier)
    if type(identifier) ~= "string" then return false end
    local first, second, third, fourth, fifth = identifier:match("^(%x+)%-(%x+)%-(%x+)%-(%x+)%-(%x+)$")
    return first ~= nil and #first == 8 and #second == 4 and #third == 4 and #fourth == 4 and #fifth == 12
  end

  local function invoke(command, argument, callback)
    local arguments = { "python3", backend, command }
    if argument ~= nil then table.insert(arguments, argument) end
    local revision = visibilityRevision
    local function complete(result)
      if closed or not visible or revision ~= visibilityRevision then return end
      if callback(resultValue(result)) ~= false then changed() end
    end
    local success, launched = pcall(noctalia.runAsync, arguments, complete)
    if not success or not launched then complete(nil) end
  end

  function instance.setVisible(value)
    if closed then return end
    if value == true and not visible then lastStatus = -math.huge end
    if value ~= true and visible then
      visibilityRevision = visibilityRevision + 1
      countryRequest = countryRequest + 1
      statusPending, requestPending = false, false
      activeControl, queuedControl = nil, nil
      snapshot.pending_station_id = ""
      if snapshot.loading then snapshot.station_message = "Choose a country to load stations." end
      snapshot.loading = false
    end
    visible = value == true
  end

  function instance.update()
    if closed or not visible then return snapshot end
    local now = noctalia.nowMs()
    if not statusPending and not requestPending and now - lastStatus >= 3000 then
      lastStatus = now
      statusPending = true
      local revision = statusRevision
      invoke("status", nil, function(value)
        statusPending = false
        if revision ~= statusRevision then return false end
        if not updateStatus(value) then
          snapshot.status = { state = "error", name = "Radio status unavailable", volume = snapshot.status.volume or 40 }
        end
      end)
    end
    return snapshot
  end

  function instance.selectCountry(code)
    if closed or not visible or type(code) ~= "string" or not code:match("^[A-Z][A-Z]$") then return false end
    if snapshot.loading and snapshot.country == code then return true end
    countryRequest = countryRequest + 1
    local revision = countryRequest
    snapshot.country = code
    snapshot.stations = {}
    directoryError, controlError = "", ""
    snapshot.loading = true
    snapshot.station_message = "Loading stations…"
    changed()
    invoke("stations", code, function(value)
      if revision ~= countryRequest then return false end
      snapshot.loading = false
      if value and type(value.stations) == "table" and (value.countrycode == nil or value.countrycode == code) then
        for index, station in ipairs(value.stations) do
          if index > 12 then break end
          if type(station) == "table" and stationIdentifier(station.id) and type(station.name) == "string"
            and station.name ~= "" and station.countrycode == code then
            table.insert(snapshot.stations, station)
          end
        end
        directoryError = type(value.error) == "string" and value.error or ""
        snapshot.station_message = #snapshot.stations > 0 and "" or "No available stations found for " .. code .. "."
      else
        directoryError = "Station directory unavailable. Try again later."
      end
      if directoryError ~= "" then snapshot.station_message = directoryError end
    end)
    return true
  end

  local function control(command, argument)
    if closed or not visible then return false end
    if requestPending then
      if command ~= "play" and command ~= "stop" then return false end
      queuedControl = { command = command, argument = argument }
      if activeControl and activeControl.command == command and activeControl.argument == argument then queuedControl = nil end
      snapshot.pending_station_id = command == "play" and argument or ""
      changed()
      return true
    end
    requestPending = true
    activeControl = { command = command, argument = argument }
    snapshot.pending_station_id = command == "play" and argument or ""
    statusRevision = statusRevision + 1
    controlError = ""
    snapshot.error = directoryError
    invoke(command, argument, function(value)
      requestPending = false
      activeControl = nil
      if value then
        local updated = updateStatus(value)
        controlError = type(value.error) == "string" and value.error ~= "" and value.error
          or (updated and "" or "Radio control failed. Try again.")
      else
        controlError = "Radio control failed. Try again."
      end
      lastStatus = -math.huge
      local nextControl = queuedControl
      queuedControl = nil
      snapshot.pending_station_id = ""
      if nextControl then control(nextControl.command, nextControl.argument) end
    end)
    changed()
    return true
  end

  function instance.play(identifier)
    if type(identifier) ~= "string" or #identifier > 64 then return false end
    for _, station in ipairs(snapshot.stations) do
      if station.id == identifier then return control("play", identifier) end
    end
    return false
  end

  function instance.stop()
    return control("stop")
  end

  function instance.setVolume(value)
    if type(value) ~= "number" or value ~= value or value < 0 or value > 100 then return false end
    return control("volume", tostring(math.floor(value)))
  end

  function instance.close()
    visible = false
    closed = true
    activeControl, queuedControl = nil, nil
    snapshot.pending_station_id = ""
    countryRequest = countryRequest + 1
  end

  return instance
end

return Radio

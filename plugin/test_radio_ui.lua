local directory = arg[0]:match("^(.*[/\\])") or "./"
local passed, failed = 0, 0
local stationId = "12345678-1234-4321-8765-123456789abc"
local otherId = "12345678-1234-4321-8765-123456789def"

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

local function status(state, volume)
  return { status = { state = state or "stopped", name = "Synthetic station", station_id = stationId,
    country = "United States", volume = volume or 40, error = "" }, error = "" }
end

local function station(identifier, country)
  return { id = identifier or stationId, name = "Synthetic station", countrycode = country or "US",
    country = "Synthetic country", latitude = 10, longitude = 20 }
end

local function fixture()
  local host = { commands = {}, changes = 0, time = 10000, launched = true }
  local native = {
    pluginDir = function() return "/mock/plugin with spaces" end,
    nowMs = function() return host.time end,
    json = { decode = function()
      if host.decodeError then error("Invalid JSON") end
      return host.decoded
    end },
    runAsync = function(arguments, callback)
      assert(type(arguments) == "table", "Commands must be direct argv arrays")
      for _, argument in ipairs(arguments) do assert(type(argument) == "string") end
      equal(arguments[1], "python3")
      equal(arguments[2], "/mock/plugin with spaces/radio.py")
      table.insert(host.commands, { arguments = arguments, callback = callback })
      if host.launchError then error("Launch failed") end
      return host.launched
    end,
  }
  local Radio = assert(loadfile(directory .. "radio_ui.luau", "t", setmetatable({ noctalia = native }, { __index = _G })))()
  host.instance = Radio.create({ onChange = function(snapshot)
    host.changes = host.changes + 1
    host.changedSnapshot = snapshot
  end })
  function host.command(name)
    for _, command in ipairs(host.commands) do
      if command.arguments[3] == name and not command.finished then return command end
    end
    error("No pending command: " .. name)
  end
  function host.complete(command, decoded, result)
    if type(command) == "string" then command = host.command(command) end
    command.finished = true
    host.decoded = decoded
    command.callback(result or { exitCode = 0, stdout = "mock JSON" })
  end
  function host.show()
    host.instance.setVisible(true)
    return host.instance.update()
  end
  function host.load(country)
    country = country or "US"
    host.instance.setVisible(true)
    equal(host.instance.selectCountry(country), true)
    host.complete("stations", { countrycode = country, stations = { station(stationId, country) }, error = "" })
    return host.changedSnapshot
  end
  return host
end

test("creation hidden render and status polling never fetch or play", function()
  local host = fixture()
  local snapshot = host.instance.update()
  equal(#host.commands, 0)
  equal(#snapshot.stations, 0)
  equal(snapshot.loading, false)
  host.show()
  equal(#host.commands, 1)
  equal(host.commands[1].arguments[3], "status")
  host.complete("status", status())
  for iteration = 1, 5 do
    host.time = host.time + 3000
    host.instance.update()
    host.complete("status", status())
  end
  for _, command in ipairs(host.commands) do equal(command.arguments[3], "status") end
end)

test("status polling is single flight and throttled", function()
  local host = fixture()
  host.show()
  host.time = host.time + 10000
  host.instance.update()
  equal(#host.commands, 1)
  host.complete("status", status("playing"))
  host.instance.update()
  equal(#host.commands, 2)
  host.complete("status", status("playing"))
  host.time = host.time + 2999
  host.instance.update()
  equal(#host.commands, 2)
  host.time = host.time + 1
  host.instance.update()
  equal(#host.commands, 3)
end)

test("country fetching requires an explicit visible valid selection", function()
  local host = fixture()
  equal(host.instance.selectCountry("US"), false)
  host.instance.setVisible(true)
  for _, code in ipairs({ "us", "USA", "U", "US;touch /tmp/no", "U\nS", "", 5, false }) do
    equal(host.instance.selectCountry(code), false)
  end
  equal(host.instance.selectCountry(nil), false)
  equal(#host.commands, 0)
  equal(host.instance.selectCountry("GB"), true)
  equal(table.concat(host.command("stations").arguments, "|"), "python3|/mock/plugin with spaces/radio.py|stations|GB")
  equal(host.changedSnapshot.loading, true)
  host.complete("stations", { countrycode = "GB", stations = { station(stationId, "GB") }, error = "" })
  equal(host.changedSnapshot.loading, false)
  equal(#host.changedSnapshot.stations, 1)
  equal(#host.commands, 1)
end)

test("late country responses cannot replace the latest selected country", function()
  local host = fixture()
  host.instance.setVisible(true)
  host.instance.selectCountry("US")
  local old = host.command("stations")
  old.finished = true
  host.instance.selectCountry("GB")
  host.complete("stations", { countrycode = "GB", stations = { station(otherId, "GB") } })
  local changes = host.changes
  host.complete(old, { countrycode = "US", stations = { station() } })
  equal(host.changes, changes)
  equal(host.changedSnapshot.country, "GB")
  equal(host.changedSnapshot.stations[1].id, otherId)
  equal(host.instance.play(stationId), false)
end)

test("only validated stations in the current loaded list may play", function()
  local host = fixture()
  local snapshot = host.load()
  for _, identifier in ipairs({ otherId, "", "https://stream.example", "$(touch /tmp/no)", 5, false, string.rep("a", 65) }) do
    equal(host.instance.play(identifier), false)
  end
  equal(host.instance.play(nil), false)
  equal(host.instance.play(stationId), true)
  equal(table.concat(host.command("play").arguments, "|"), "python3|/mock/plugin with spaces/radio.py|play|" .. stationId)
  equal(snapshot.status.state, "stopped", "Playback must not be optimistic")
  host.complete("play", status("playing", 60))
  equal(snapshot.status.state, "playing")
  equal(snapshot.status.volume, 60)
  host.instance.selectCountry("GB")
  equal(host.instance.play(stationId), false)
end)

test("malformed mismatched and oversized station results stay bounded", function()
  local host = fixture()
  host.instance.setVisible(true)
  host.instance.selectCountry("US")
  local stations = { false, 5, "bad", {}, station("bad"), station(stationId, "GB"), station() }
  for index = 1, 20 do table.insert(stations, station(otherId)) end
  host.complete("stations", { countrycode = "US", stations = stations })
  equal(#host.changedSnapshot.stations, 6)
  host.instance.selectCountry("US")
  host.complete("stations", { countrycode = "GB", stations = { station() } })
  equal(#host.changedSnapshot.stations, 0)
  assert(host.changedSnapshot.error:find("unavailable", 1, true))
end)

test("controls are serialized and volume uses bounded fixed arguments", function()
  local host = fixture()
  host.load()
  equal(host.instance.play(stationId), true)
  equal(host.instance.play(stationId), true)
  equal(host.instance.setVolume(30), false)
  local commands = #host.commands
  host.instance.update()
  equal(#host.commands, commands)
  host.complete("play", status("playing"))
  for _, value in ipairs({ -1, 101, math.huge, -math.huge, 0 / 0, "40", false }) do
    equal(host.instance.setVolume(value), false)
  end
  equal(host.instance.setVolume(nil), false)
  for _, value in ipairs({ 0, 100, 42.9 }) do
    equal(host.instance.setVolume(value), true)
    equal(host.command("volume").arguments[4], tostring(math.floor(value)))
    host.complete("volume", status("playing", math.floor(value)))
  end
  equal(host.instance.stop(), true)
  equal(#host.command("stop").arguments, 3)
  host.complete("stop", status("stopped"))
end)

test("clicking another station switches directly and rapid clicks keep the latest selection", function()
  local host = fixture()
  local snapshot = host.load()
  local lastId = "12345678-1234-4321-8765-123456789aaa"
  table.insert(snapshot.stations, station(otherId))
  table.insert(snapshot.stations, station(lastId))
  equal(host.instance.play(stationId), true)
  local count = #host.commands
  equal(host.instance.play(otherId), true)
  equal(host.instance.play(lastId), true)
  equal(#host.commands, count)
  equal(snapshot.pending_station_id, lastId)
  host.complete("play", status("playing"))
  equal(#host.commands, count + 1)
  equal(host.command("play").arguments[4], lastId)
  equal(snapshot.pending_station_id, lastId)
  host.complete("play", status("playing"))
  equal(snapshot.pending_station_id, "")
  equal(host.instance.play(otherId), true)
  equal(host.command("play").arguments[4], otherId)
  for _, command in ipairs(host.commands) do assert(command.arguments[3] ~= "stop") end
end)

test("Stop replaces a queued station instead of letting playback restart", function()
  local host = fixture()
  local snapshot = host.load()
  table.insert(snapshot.stations, station(otherId))
  host.instance.play(stationId)
  host.instance.play(otherId)
  equal(host.instance.stop(), true)
  equal(snapshot.pending_station_id, "")
  host.complete("play", status("playing"))
  equal(host.commands[#host.commands].arguments[3], "stop")
  local count = #host.commands
  host.complete("stop", status("stopped"))
  equal(#host.commands, count)
  equal(snapshot.status.state, "stopped")
end)

test("hidden or closed views cancel queued station switches", function()
  for _, close in ipairs({ false, true }) do
    local host = fixture()
    local snapshot = host.load()
    table.insert(snapshot.stations, station(otherId))
    host.instance.play(stationId)
    host.instance.play(otherId)
    local count = #host.commands
    if close then host.instance.close() else host.instance.setVisible(false) end
    host.complete("play", status("playing"))
    equal(#host.commands, count)
    equal(snapshot.pending_station_id, "")
  end
end)

test("a failed in-flight control still honors the latest explicit station click", function()
  local host = fixture()
  local snapshot = host.load()
  table.insert(snapshot.stations, station(otherId))
  host.instance.play(stationId)
  host.instance.play(otherId)
  host.complete("play", nil, { exitCode = 1 })
  equal(host.command("play").arguments[4], otherId)
  equal(snapshot.pending_station_id, otherId)
end)

test("old status callbacks cannot overwrite a newer control result", function()
  local host = fixture()
  host.load()
  local snapshot = host.show()
  local old = host.command("status")
  equal(host.instance.play(stationId), true)
  host.complete("play", status("playing", 70))
  host.complete(old, status("stopped", 10))
  equal(snapshot.status.state, "playing")
  equal(snapshot.status.volume, 70)
  host.instance.update()
  host.complete("status", status("playing", 70))
end)

test("hidden callbacks cannot mutate or publish and showing uses local cache", function()
  local host = fixture()
  local snapshot = host.load()
  host.show()
  local oldStatus = host.command("status")
  equal(host.instance.play(stationId), true)
  local oldPlay = host.command("play")
  host.instance.setVisible(false)
  local changes, commands = host.changes, #host.commands
  host.complete(oldPlay, status("playing", 90))
  host.complete(oldStatus, status("playing", 80))
  host.time = host.time + 10000
  host.instance.update()
  equal(host.changes, changes)
  equal(#host.commands, commands)
  equal(snapshot.status.state, "stopped")
  equal(host.instance.stop(), false)
  equal(host.instance.play(stationId), false)
  equal(host.instance.setVolume(10), false)
  equal(host.instance.selectCountry("US"), false)
  host.show()
  equal(#host.commands, commands + 1)
  equal(host.commands[#host.commands].arguments[3], "status")
  equal(#snapshot.stations, 1)
  host.complete("status", status("playing", 90))
  equal(snapshot.status.state, "playing")
end)

test("hidden country callbacks cannot return after a new visibility generation", function()
  local host = fixture()
  host.instance.setVisible(true)
  host.instance.selectCountry("US")
  local old = host.command("stations")
  old.finished = true
  host.instance.setVisible(false)
  equal(host.instance.update().loading, false)
  host.instance.setVisible(true)
  host.instance.selectCountry("GB")
  host.complete(old, { countrycode = "US", stations = { station() } })
  equal(host.changedSnapshot.country, "GB")
  equal(host.changedSnapshot.loading, true)
  equal(#host.changedSnapshot.stations, 0)
end)

test("close never stops playback or allows late callbacks and requests", function()
  local host = fixture()
  host.load()
  host.instance.play(stationId)
  local pending = host.command("play")
  local changes, commands = host.changes, #host.commands
  host.instance.close()
  host.instance.close()
  host.complete(pending, status("playing"))
  host.instance.setVisible(true)
  host.instance.update()
  equal(host.instance.play(stationId), false)
  equal(host.instance.stop(), false)
  equal(host.instance.setVolume(20), false)
  equal(host.instance.selectCountry("GB"), false)
  equal(host.changes, changes)
  equal(#host.commands, commands)
end)

test("status failures do not preserve misleading playing state", function()
  local responses = {
    { exitCode = 1, stdout = "mock JSON" },
    { exitCode = 0, stdout = "mock JSON", timedOut = true },
    { exitCode = 0, stdout = "mock JSON", stdoutTruncated = true },
  }
  for _, response in ipairs(responses) do
    local host = fixture()
    local snapshot = host.show()
    host.complete("status", status("playing"), response)
    equal(snapshot.status.state, "error")
    equal(snapshot.status.name, "Radio status unavailable")
    host.time = host.time + 3000
    host.instance.update()
    host.complete("status", status("playing"))
    equal(snapshot.status.state, "playing")
  end
end)

test("malformed status JSON and fields remain safe", function()
  for _, decoded in ipairs({ false, "text", {}, { status = {} }, status("unknown"), status("playing", math.huge), status("playing", 0 / 0) }) do
    local host = fixture()
    local snapshot = host.show()
    host.complete("status", decoded)
    equal(snapshot.status.state, "error")
  end
  local host = fixture()
  local snapshot = host.show()
  host.decodeError = true
  host.complete("status", status("playing"))
  equal(snapshot.status.state, "error")
end)

test("failed launches release pending state without automatic retry loops", function()
  for _, throws in ipairs({ true, false }) do
    local host = fixture()
    host.launched = false
    host.launchError = throws
    local snapshot = host.show()
    equal(snapshot.status.state, "error")
    host.instance.update()
    equal(#host.commands, 1)
    equal(host.instance.selectCountry("US"), true)
    equal(snapshot.loading, false)
    assert(snapshot.error:find("unavailable", 1, true))
    equal(host.instance.stop(), true)
    equal(snapshot.error, "Station directory unavailable. Try again later.")
    equal(host.instance.stop(), true)
  end
end)

test("directory and control errors are visible without claiming success", function()
  local host = fixture()
  host.load()
  host.instance.play(stationId)
  local failure = status("stopped")
  failure.error = "Station is unavailable"
  host.complete("play", failure)
  equal(host.changedSnapshot.error, failure.error)
  equal(host.changedSnapshot.status.state, "stopped")
  host.instance.stop()
  host.complete("stop", {})
  equal(host.changedSnapshot.error, "Radio control failed. Try again.")
  host.instance.selectCountry("GB")
  host.complete("stations", { stations = {}, error = "Directory timeout" })
  equal(host.changedSnapshot.error, "Directory timeout")
  equal(#host.changedSnapshot.stations, 0)
end)

test("countries outside the original shortcut list use the same fixed API", function()
  local host = fixture()
  host.instance.setVisible(true)
  for _, country in ipairs({ "AR", "CL", "CO", "EG", "NG", "KE", "PK", "BD", "ID", "TH", "VN", "KR", "SE", "NO", "PL", "UA", "TR", "GR", "PT", "IE", "IS", "AX", "VA", "PS", "TW", "AQ" }) do
    equal(host.instance.selectCountry(country), true)
    local command = host.command("stations")
    equal(command.arguments[4], country)
    equal(#command.arguments, 4)
    host.complete(command, { countrycode = country, stations = { station(stationId, country) }, error = "" })
    equal(host.changedSnapshot.country, country)
    equal(#host.changedSnapshot.stations, 1)
    equal(host.changedSnapshot.station_message, "")
  end
  for _, command in ipairs(host.commands) do equal(command.arguments[3], "stations") end
end)

test("repeated clicks while the same country loads do not duplicate requests", function()
  local host = fixture()
  host.instance.setVisible(true)
  host.instance.selectCountry("IS")
  local changes = host.changes
  for iteration = 1, 10 do equal(host.instance.selectCountry("IS"), true) end
  equal(#host.commands, 1)
  equal(host.changes, changes)
  host.complete("stations", { countrycode = "IS", stations = {}, error = "" })
  equal(host.instance.selectCountry("IS"), true)
  equal(#host.commands, 2, "An explicit retry after completion must still work")
end)

test("rapid country switches ignore both stale successes and failures", function()
  local host = fixture()
  host.instance.setVisible(true)
  local pending = {}
  for _, country in ipairs({ "US", "JP", "CA", "IS" }) do
    host.instance.selectCountry(country)
    pending[#pending + 1] = host.command("stations")
    pending[#pending].finished = true
  end
  local changes = host.changes
  host.complete(pending[3], { stations = {}, error = "Old country failed" })
  host.complete(pending[1], { countrycode = "US", stations = { station() } })
  equal(host.changedSnapshot.loading, true)
  equal(host.changedSnapshot.station_message, "Loading stations…")
  equal(host.changes, changes)
  host.complete(pending[4], { countrycode = "IS", stations = { station(stationId, "IS") } })
  changes = host.changes
  host.complete(pending[2], nil, { exitCode = 1 })
  equal(host.changes, changes)
  equal(host.changedSnapshot.country, "IS")
  equal(host.changedSnapshot.loading, false)
  equal(host.changedSnapshot.error, "")
  equal(host.changedSnapshot.stations[1].countrycode, "IS")
end)

test("empty countries distinguish no results from never selected and failed", function()
  local host = fixture()
  local snapshot = host.instance.update()
  equal(snapshot.station_message, "Choose a country to load stations.")
  host.instance.setVisible(true)
  host.instance.selectCountry("AQ")
  equal(snapshot.station_message, "Loading stations…")
  host.complete("stations", { countrycode = "AQ", stations = {}, error = "" })
  equal(snapshot.station_message, "No available stations found for AQ.")
  equal(snapshot.error, "")
  equal(host.instance.play(stationId), false)
  host.instance.selectCountry("AQ")
  host.complete("stations", { stations = {}, error = "Directory timeout" })
  equal(snapshot.station_message, "Directory timeout")
  equal(snapshot.error, "Directory timeout")
  host.instance.selectCountry("AQ")
  host.instance.setVisible(false)
  equal(snapshot.station_message, "Choose a country to load stations.")
  equal(snapshot.loading, false)
end)

test("an older playback response cannot erase a newer country failure", function()
  local host = fixture()
  local snapshot = host.load()
  host.instance.play(stationId)
  host.instance.selectCountry("IS")
  host.complete("stations", { stations = {}, error = "Country directory unavailable" })
  host.complete("play", status("playing"))
  equal(snapshot.error, "Country directory unavailable")
  equal(snapshot.station_message, "Country directory unavailable")
  equal(snapshot.status.state, "playing", "Previously selected playback remains independent")
  equal(snapshot.country, "IS")
  host.instance.setVolume(20)
  host.complete("volume", status("playing", 20))
  equal(snapshot.error, "Country directory unavailable")
end)

test("a directory success cannot erase a newer playback control failure", function()
  local host = fixture()
  host.load()
  host.instance.selectCountry("IS")
  host.instance.stop()
  local failure = status("playing")
  failure.error = "Radio control unavailable"
  host.complete("stop", failure)
  host.complete("stations", { countrycode = "IS", stations = { station(stationId, "IS") } })
  equal(host.changedSnapshot.error, "Radio control unavailable")
  equal(host.changedSnapshot.station_message, "")
  equal(host.changedSnapshot.stations[1].countrycode, "IS")
end)

io.stdout:write(string.format("Radio UI: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

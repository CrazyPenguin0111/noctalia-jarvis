local directory = arg[0]:match("^(.*[/\\])") or "./"
local passed = 0
local failed = 0
local nativeMath = setmetatable({ atan2 = math.atan2 or math.atan }, { __index = math })
local geographyEnvironment = setmetatable({ math = nativeMath, require = function(name)
  assert(name == "./geography_data.luau" or name:match("^%./geography_bands/band%-%d%d%d%.luau$"))
  return assert(loadfile(directory .. name:sub(3)))()
end }, { __index = _G })
local Geography = assert(loadfile(directory .. "geography.luau", "t", geographyEnvironment))()

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then passed = passed + 1 else failed = failed + 1; io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n") end
end

local function walk(node, callback)
  callback(node)
  for _, child in ipairs(node.children or {}) do walk(child, callback) end
end

local function create(populated)
  local runtime = { actions = {}, changed = 0, snapshot = { country = "US", stations = {}, status = { state = "stopped", volume = 40 }, error = "" } }
  if populated then
    for index = 1, 12 do table.insert(runtime.snapshot.stations, { id = tostring(index), name = "Test station " .. tostring(index), latitude = 40, longitude = -73 }) end
  end
  local native = {
    create = function(options)
      return {
        setVisible = function(value) runtime.visible = value end,
        update = function() return runtime.snapshot end,
        close = function() runtime.closed = true end,
        selectCountry = function(value) table.insert(runtime.actions, { action = "country", value = value }); runtime.snapshot.country = value; options.onChange(runtime.snapshot) end,
        play = function(value) table.insert(runtime.actions, { action = "play", value = value }) end,
        stop = function() table.insert(runtime.actions, { action = "stop" }) end,
        setVolume = function(value) table.insert(runtime.actions, { action = "volume", value = value }) end,
      }
    end,
  }
  local environment = setmetatable({
    math = nativeMath,
    require = function(name)
      if name == "./geography.luau" then return Geography end
      assert(name == "./radio_ui.luau"); return native
    end,
    ui = setmetatable({}, { __index = function(_, name) return function(properties, children)
      assert(name ~= "scroll", "radio UI must not scroll")
      if properties.width then assert(properties.width > 0) end
      if properties.height then assert(properties.height > 0) end
      return { kind = name, props = properties, children = children or {} }
    end end }),
  }, { __index = _G })
  runtime.view = assert(loadfile(directory .. "globe.luau", "t", environment))().create({ onPointerLeave = "onGlobeLeave", onChange = function() runtime.changed = runtime.changed + 1 end })
  runtime.view.setVisible(true)
  runtime.view.update()
  return runtime
end

test("all frame assets exist and are original vector images", function()
  for index = 0, 47 do
    local handle = assert(io.open(directory .. string.format("assets/globe/frame-%02d.svg", index)))
    local content = handle:read("a")
    handle:close()
    assert(content:match("^<svg") and content:find("<circle", 1, true))
  end
end)

test("render and animation never load or play stations automatically", function()
  local runtime = create(true)
  for _, dimensions in ipairs({ { 620, 390 }, { 360, 390 }, { 180, 300 } }) do
    local tree = runtime.view.render(dimensions[1], dimensions[2])
    assert(tree.props.width == dimensions[1] and tree.props.height == dimensions[2])
    local rows = 0
    walk(tree, function(node) if (node.props.key or ""):match("^station%-") then rows = rows + 1 end end)
    assert(rows <= (dimensions[1] >= 500 and 7 or dimensions[1] < 300 and 1 or 2))
    runtime.view.tick(100)
  end
  assert(#runtime.actions == 0)
end)

local function find(tree, key)
  local result
  walk(tree, function(node) if node.props.key == key then result = node end end)
  return result
end

test("all countries and territories are reachable without scrolling or requests", function()
  local runtime = create(false)
  local countries = {}
  find(runtime.view.render(620, 390), "country-picker-open").props.onClick()
  for pageIndex = 1, 40 do
    local tree = runtime.view.render(620, 390)
    walk(tree, function(node)
      local code = (node.props.key or ""):match("^country%-choice%-(%u%u)$")
      if code then countries[code] = node end
    end)
    find(tree, "country-page-next").props.onClick()
  end
  assert(#runtime.actions == 0)
  local count = 0
  for _ in pairs(countries) do count = count + 1 end
  assert(count == 250, tostring(count))
  assert(countries.ZA and countries.SG and countries.FJ and countries.BQ and countries.XK)
  countries.ZA.props.onClick()
  assert(runtime.actions[1].action == "country" and runtime.actions[1].value == "ZA")
end)

test("station playback only follows explicit selection", function()
  local runtime = create(true)
  local station = nil
  walk(runtime.view.render(480, 450), function(node) if node.props.key == "station-1" then station = node end end)
  assert(station and #runtime.actions == 0)
  station.props.onClick()
  assert(runtime.actions[1].action == "play" and runtime.actions[1].value == "1")
end)

test("hidden globe stops animation and closes the radio view", function()
  local runtime = create(false)
  runtime.view.tick(100)
  local changed = runtime.changed
  runtime.view.setVisible(false)
  runtime.view.tick(100)
  assert(runtime.changed == changed)
  runtime.view.close()
  assert(runtime.closed)
end)

test("animation retains a fixed bounded image pool without asynchronous path swaps", function()
  local runtime = create(false)
  local paths = {}
  for sample = 1, 12 do
    local images, visible = 0, 0
    walk(runtime.view.render(480, 450), function(node)
      if node.kind == "image" then
        images = images + 1
        if paths[node.props.key] then assert(paths[node.props.key] == node.props.path, "frame image changed path") end
        paths[node.props.key] = node.props.path
        if node.props.opacity > 0 then visible = visible + 1 end
      end
    end)
    assert(images == 48 and visible == 1)
    runtime.view.tick(200)
  end
  assert(#runtime.actions == 0)
end)

test("geography resolves actual countries and separate overseas territories", function()
  for _, sample in ipairs({
    { -100, 40, "US" }, { -106, 56, "CA" }, { -102, 23, "MX" }, { -52, -14, "BR" },
    { 2, 46, "FR" }, { 10, 51, "DE" }, { -2, 54, "GB" }, { 24, -29, "ZA" },
    { 78, 21, "IN" }, { 138, 36, "JP" }, { 134, -25, "AU" }, { 172.6, -43.5, "NZ" },
    { -53, 4, "GF" }, { 55.53, -21.11, "RE" }, { 20.86, 42.59, "XK" },
    { 178, -17.8, "FJ" }, { -179.95, -16.5, "FJ" }, { 178, 66, "RU" }, { -175, 66, "RU" },
    { 28.5, -29.5, "LS" }, { 12.434, 41.902, "VA" },
  }) do
    local country = Geography.lookup(sample[1], sample[2])
    assert(country and country[1] == sample[3], string.format("%s,%s expected %s got %s", sample[1], sample[2], sample[3], country and country[1] or "nil"))
  end
end)

test("oceans and polygon holes never select nearest countries", function()
  for _, sample in ipairs({ { -30, 0 }, { -140, 0 }, { 80, -30 }, { 0, 0 }, { 500, 20 } }) do
    assert(Geography.lookup(sample[1], sample[2]) == nil, tostring(sample[1]) .. "," .. tostring(sample[2]))
  end
  assert(Geography.lookup(0 / 0, 0) == nil)
end)

test("projection round trips every visible hemisphere and rejects back faces", function()
  for frame = 0, 47 do
    for _, sample in ipairs({ { -100, 40 }, { 2, 46 }, { 138, 36 }, { 178, -17.8 }, { -175, 66 } }) do
      local horizontal, vertical = Geography.project(sample[1], sample[2], frame)
      if horizontal then
        local longitude, latitude = Geography.unproject(horizontal, vertical, frame)
        local difference = (longitude - sample[1] + 180) % 360 - 180
        assert(math.abs(difference) < 0.000001 and math.abs(latitude - sample[2]) < 0.000001)
        assert(Geography.hit(horizontal, vertical, frame)[1] == Geography.lookup(sample[1], sample[2])[1])
      end
    end
  end
  assert(Geography.project(180, 0, 0) == nil)
  assert(Geography.project(0, 0, 24) == nil)
  for _, sample in ipairs({ { 0, 0 }, { 1, 1 }, { -1, 0.5 }, { "invalid", 0.5 }, { 0/0, 0.5 } }) do assert(Geography.hit(sample[1], sample[2], 0) == nil) end
end)

local function activeFrame(tree)
  local frame
  walk(tree, function(node)
    if node.kind == "image" and node.props.opacity == 1 then frame = tonumber(node.props.key:match("(%d+)$")) end
  end)
  return frame
end

test("hover uses the rendered frame freezes rotation and click only loads its country", function()
  local runtime = create(false)
  local tree = runtime.view.render(620, 390)
  local pointer = assert(find(tree, "country-pointer"))
  assert(pointer.props.onPointerLeave == "onGlobeLeave")
  local horizontal, vertical = Geography.project(2, 46, activeFrame(tree))
  pointer.props.onPointerMove(tostring(horizontal), tostring(vertical))
  for iteration = 1, 15 do runtime.view.tick(200) end
  local hovered = runtime.view.render(620, 390)
  assert(activeFrame(hovered) == activeFrame(tree))
  local nameFound = false
  walk(hovered, function(node) if node.props.text == "France" then nameFound = true end end)
  assert(nameFound and #runtime.actions == 0)
  find(hovered, "radio-earth").props.onClick()
  assert(#runtime.actions == 1 and runtime.actions[1].action == "country" and runtime.actions[1].value == "FR")
  for iteration = 1, 15 do runtime.view.tick(200) end
  assert(activeFrame(runtime.view.render(620, 390)) == activeFrame(tree))
  find(hovered, "radio-earth").props.onClick()
  assert(#runtime.actions == 2 and runtime.actions[2].value == "FR")
end)

test("ocean outside and stale pointer clicks have no effects", function()
  local runtime = create(false)
  local tree = runtime.view.render(620, 390)
  local pointer = find(tree, "country-pointer")
  for _, location in ipairs({ { 0, 0 }, { Geography.project(-30, 0, 0) } }) do
    pointer.props.onPointerMove(location[1], location[2])
    find(tree, "radio-earth").props.onClick()
  end
  local horizontal, vertical = Geography.project(2, 46, 0)
  pointer.props.onPointerMove(horizontal, vertical)
  runtime.view.pointerLeave()
  find(tree, "radio-earth").props.onClick()
  pointer.props.onPointerMove(horizontal, vertical)
  runtime.view.setVisible(false)
  find(tree, "radio-earth").props.onClick()
  assert(#runtime.actions == 0)
end)

test("explicit rotation arrows reach another hemisphere and pause is persistent", function()
  local runtime = create(false)
  for iteration = 1, 6 do find(runtime.view.render(620, 390), "rotate-east").props.onClick() end
  assert(activeFrame(runtime.view.render(620, 390)) == 24)
  find(runtime.view.render(620, 390), "rotate-toggle").props.onClick()
  for iteration = 1, 10 do runtime.view.tick(200) end
  assert(activeFrame(runtime.view.render(620, 390)) == 24)
  find(runtime.view.render(620, 390), "rotate-toggle").props.onClick()
  for iteration = 1, 10 do runtime.view.tick(200) end
  assert(activeFrame(runtime.view.render(620, 390)) ~= 24)
  assert(#runtime.actions == 0)
end)

test("empty directory response is shown honestly", function()
  local runtime = create(false)
  runtime.snapshot.station_message = "No available stations found for AQ."
  runtime.view.update()
  local found = false
  walk(runtime.view.render(620, 390), function(node) if node.props.text == runtime.snapshot.station_message then found = true end end)
  assert(found)
end)

test("hit-test errors cannot strand the globe in hover pause", function()
  local runtime = create(false)
  local tree = runtime.view.render(620, 390)
  local original = Geography.hit
  Geography.hit = function() error("Synthetic hit-test failure") end
  find(tree, "country-pointer").props.onPointerMove("0.5", "0.5")
  Geography.hit = original
  for iteration = 1, 10 do runtime.view.tick(200) end
  assert(activeFrame(runtime.view.render(620, 390)) ~= activeFrame(tree))
  assert(#runtime.actions == 0)
end)

test("cold-load chunks and indexed edge parsing stay bounded", function()
  for band = 0, 179 do
    local path = directory .. string.format("geography_bands/band-%03d.luau", band)
    local handle = assert(io.open(path))
    assert(#handle:read("a") <= 90000)
    handle:close()
    local data = assert(loadfile(path))()
    for _, candidates in pairs(data.cells) do assert(#candidates <= 32) end
    for _, polygon in ipairs(data.polygons) do
      local count = 0
      for coordinate in polygon[6]:gmatch("[^,]+") do assert(tonumber(coordinate)); count = count + 1 end
      assert(count <= 1600 and count % 4 == 0, tostring(count))
    end
  end
end)

io.write(string.format("Globe tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

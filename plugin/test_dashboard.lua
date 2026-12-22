local directory = arg[0]:match("^(.*[/\\])") or "./"
local Layout = dofile(directory .. "layout.luau")
local passed = 0
local failed = 0

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then passed = passed + 1 else failed = failed + 1; io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n") end
end

local function walk(node, callback)
  callback(node)
  for _, child in ipairs(node.children or {}) do walk(child, callback) end
end

local function runtime(kind, width, height, snapshot, phase)
  local result = { actions = {}, renders = {}, closed = false, monitorVisible = false, sections = {}, visibleSections = {} }
  local values = {
    ["dashboard-layout"] = Layout.compute(width, height, 480, true),
    ["dashboard-visible"] = true,
    status = { phase = phase or "idle", history = {}, usage = { today = { requests = 2, total_tokens = 123 } } },
  }
  local watchers = {}
  local monitor = { cpu = { primary = "22%", percent = 22, detail = "42°C", history = { 0.2, 0.22 } }, network = { primary = "↓ 1 KiB/s ↑ 2 KiB/s", detail = "Recent peak 3 KiB/s · auto-scaled", rxHistory = { 0.2, 0.3 }, txHistory = { 0.4, 0.6 } } }
  local common = {
    initial = {},
    phaseLabel = function(state) return string.upper(state.phase) end,
    active = function(state) return state.phase == "thinking" end,
    listenGlyph = function() return "microphone" end,
    listen = function() table.insert(result.actions, "listen") end,
    send = function(action) table.insert(result.actions, action) end,
    openSettings = function() table.insert(result.actions, "settings") end,
    openChat = function() table.insert(result.actions, "review") end,
  }
  local uiMock = setmetatable({}, { __index = function(_, name)
    return function(properties, children)
      if properties.width then assert(properties.width >= 0, name .. " negative width") end
      if properties.height then assert(properties.height >= 0, name .. " negative height") end
      return { kind = name, props = properties, children = children or {} }
    end
  end })
  local native = {
    getConfig = function() return false end,
    nowMs = function() return 100000 end,
    formatTime = function(format) return format == "%H" and "12" or "12:00" end,
    runAsync = function() return false end,
    json = { decode = function() return nil end },
    setUpdateInterval = function() end,
    state = {
      get = function(key) return values[key] end,
      set = function(key, value) values[key] = value; if watchers[key] then watchers[key](value) end end,
      watch = function(key, callback) watchers[key] = callback end,
    },
  }
  local modules = {
    ["./common.luau"] = common,
    ["./monitor.luau"] = { create = function() return {
      setVisible = function(value) result.monitorVisible = value end,
      update = function() return monitor end,
      close = function() result.monitorVisible = false end,
    } end },
    ["./desktop_data.luau"] = { create = function(options)
      result.section = options.section
      table.insert(result.sections, options.section)
      options.onChange(snapshot or {})
      return {
        setVisible = function(value) result.visible = value; result.visibleSections[options.section] = value end,
        update = function() options.onChange(snapshot or {}) end,
        action = function(action) table.insert(result.actions, action) end,
        close = function() result.closed = true end,
      }
    end },
    ["./globe.luau"] = { create = function() return {
      setVisible = function() end,
      update = function() end,
      tick = function() end,
      close = function() end,
      render = function(width, height) return uiMock.column({ key = "world-radio", width = width, height = height }, {}) end,
    } end },
  }
  local environment = setmetatable({
    ui = uiMock, noctalia = native,
    math = setmetatable({ clamp = function(value, minimum, maximum) return math.min(maximum, math.max(minimum, value)) end }, { __index = math }),
    require = function(name) return assert(modules[name], name) end,
    layer = { render = function(tree) result.tree = tree; table.insert(result.renders, tree) end, setNeedsFrameTick = function() end },
  }, { __index = _G })
  local chunk = assert(loadfile(directory .. "dashboard.luau", "t", environment))
  result.view = chunk().create(kind)
  result.native = native
  return result
end

test("preferred name updates the bounded greeting without starting a task", function()
  for _, name in ipairs({ "", "Captain", "Élodie", string.rep("Long Name ", 6) }) do
    local instance = runtime("greeting", 800, 600)
    instance.native.state.set("status", { phase = "idle", preferred_name = name })
    local greeting
    walk(instance.tree, function(node)
      if node.props.key == "personalized-greeting" then greeting = node end
    end)
    assert(greeting and greeting.props.text == "Good afternoon" .. (name == "" and "." or ", " .. name .. "."))
    assert(greeting.props.maxWidth <= instance.tree.props.width)
    assert(greeting.props.maxLines == 1)
    assert(#instance.actions == 0)
  end
end)

local populated = {
  weather = { available = true, location = "Preview location", temperature = "12°F", condition = "Cloudy", detail = "Reported by configured weather service" },
  connections = { wifi = { status = "Connected", name = "Preview network" }, ethernet = { status = "Disconnected" }, bluetooth = { status = "Enabled", detail = "1 connected device" } },
  clipboard = { available = true, revealed = false, kind = "Text", detail = "Hidden until Reveal" },
  capture = { recording = false, detail = "Not recording" },
}

for _, dimensions in ipairs({ { 3413, 960 }, { 1600, 1000 }, { 800, 600 } }) do
  test("all dashboard surfaces render safely at " .. dimensions[1] .. "x" .. dimensions[2], function()
    for _, kind in ipairs({ "history", "status", "controls", "header", "greeting", "backdrop" }) do
      local instance = runtime(kind, dimensions[1], dimensions[2], populated)
      assert(instance.tree, kind .. " did not render")
      walk(instance.tree, function(node) assert(node.kind ~= "scroll", "desktop dashboard must not scroll") end)
      assert(#instance.actions == 0, kind .. " performed an action while rendering")
      instance.view.update()
      assert(#instance.actions == 0, kind .. " performed an action while polling")
      instance.view.close()
    end
  end)
end

test("all five telemetry readings are consolidated in one panel", function()
  local instance = runtime("history", 3413, 960)
  local identifiers = {}
  walk(instance.tree, function(node) if node.props.key then identifiers[node.props.key] = true end end)
  for _, name in ipairs({ "system-monitor", "monitor-cpu", "monitor-ram", "monitor-gpu", "monitor-storage", "monitor-network", "notifications" }) do assert(identifiers[name], "missing " .. name) end
end)

test("desktop greeting uses Hey Jarvis and preserves the radio listening override", function()
  local instance = runtime("greeting", 3413, 960)
  instance.native.state.set("status", { phase = "idle", wake_enabled = true, wake_listening = true })
  local found = false
  walk(instance.tree, function(node)
    if node.props.text == "Say Hey Jarvis when you need me." then found = true end
    assert(node.props.text ~= "Say Jarvis when you need me.")
  end)
  assert(found and #instance.actions == 0)
  instance.native.state.set("status", { phase = "idle", wake_enabled = true, radio_playing = true })
  found = false
  walk(instance.tree, function(node)
    if node.props.text == "Radio playing · use Talk or stop radio" then found = true end
  end)
  assert(found and #instance.actions == 0)
end)

test("capture and clipboard buttons never execute before explicit clicks", function()
  for _, kind in ipairs({ "status", "controls" }) do
    local instance = runtime(kind, 3413, 960, populated)
    walk(instance.tree, function(node)
      if node.props.onClick and node.children[2] and node.children[2].props.text == (kind == "status" and "REGION" or "REVEAL") then node.props.onClick() end
    end)
    assert(instance.actions[1] == (kind == "status" and "screenshot-region" or "clipboard-reveal"))
    instance.native.state.set("dashboard-visible", false)
    assert(instance.visible == false)
    instance.view.close()
    assert(instance.closed)
  end
end)

test("desktop confirmation offers review but never direct approval", function()
  local instance = runtime("status", 3413, 960, populated, "confirming")
  local review = false
  walk(instance.tree, function(node)
    local label = node.props.text or ""
    assert(label ~= "Approve action" and label ~= "APPROVE")
    if label == "REVIEW ACTION" then review = true end
  end)
  assert(review)
  assert(#instance.actions == 0)
end)

test("missing services and text clipboard preview remain safe", function()
  for _, snapshot in ipairs({ {}, { clipboard = { revealed = true, text = string.rep("Private preview\n", 60) } } }) do
    local instance = runtime("controls", 3413, 960, snapshot)
    assert(instance.tree)
    assert(#instance.actions == 0)
  end
end)

test("all utility cards dock into their own sidebar without duplicate globe instances", function()
  local expected = {
    history = { "system-monitor", "notifications" },
    controls = { "ai-usage", "clipboard" },
    status = { "weather", "connections", "screen-capture", "voice-controls" },
  }
  for kind, keys in pairs(expected) do
    local instance = runtime(kind, 3413, 960, populated)
    local found = {}
    walk(instance.tree, function(node)
      if node.props.key then found[node.props.key] = true end
      assert(node.props.key ~= "world-radio", "radio must have exactly one dedicated sidebar layer")
      assert(node.props.key ~= "wide-footer" and node.props.key ~= "medium-footer", "center footer must be removed")
    end)
    for _, key in ipairs(keys) do assert(found[key], kind .. " missing " .. key) end
    assert(instance.tree.props.width == 620)
  end
end)

test("right sidebar isolates capture polling and closes both data helpers", function()
  local instance = runtime("status", 3413, 960, populated)
  assert(#instance.sections == 2 and instance.sections[1] == "status" and instance.sections[2] == "capture")
  instance.native.state.set("dashboard-visible", false)
  assert(instance.visibleSections.status == false and instance.visibleSections.capture == false)
  instance.view.close()
  assert(instance.closed)
end)

io.write(string.format("Dashboard tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

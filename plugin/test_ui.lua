local directory = arg[0]:match("^(.*[/\\])") or "./"
local Layout = dofile(directory .. "layout.luau")
local passed = 0
local failed = 0
local surfaceNames = {
  "hud", "dashboard-backdrop", "dashboard-header", "dashboard-greeting",
  "dashboard-history", "dashboard-status", "dashboard-controls", "dashboard-globe",
}

local function equal(actual, expected, label)
  assert(actual == expected, (label or "value") .. ": expected " .. tostring(expected) .. ", got " .. tostring(actual))
end

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then
    passed = passed + 1
  else
    failed = failed + 1
    io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n")
  end
end

local function loadLuau(filename, environment)
  local handle = assert(io.open(directory .. filename, "r"))
  local source = handle:read("a")
  handle:close()
  source = source:gsub("([%a_][%w_]*)%s*%+=%s*([^\r\n]+)", "%1 = %1 + %2")
  assert(load(source, "@" .. directory .. filename, "t", environment))()
end

local function mockedRuntime(config)
  local runtime = {
    config = config or { icon_size = 480, appearance = "dashboard", dashboard_visible = true },
    values = {}, watchers = {}, configurations = {}, visibility = {}, events = {}, renders = {}, notifications = {},
    instances = {}, layerFocus = {},
    outputs = { { name = "DP-2", width = 800, height = 600 }, { name = "DP-1", width = 1920, height = 1080 } },
    focused = "DP-1", response = { phase = "idle" },
  }
  local function preferredOutput()
    for _, output in ipairs(runtime.outputs) do
      if output.name == runtime.focused then return output end
    end
    return runtime.outputs[1]
  end
  local function syncInstances(identifier)
    local instances = {}
    local configured = runtime.configurations[identifier] or {}
    local target = configured.output or "focused"
    if runtime.visibility[identifier] then
      for _, output in ipairs(runtime.outputs) do
        if target == "all" or (target == "focused" and output == runtime.layerFocus[identifier])
          or (target ~= "focused" and output.name == target) then
          table.insert(instances, output)
        end
      end
    end
    runtime.instances[identifier] = instances
  end
  runtime.changeOutputs = function(outputs, focused)
    runtime.outputs = outputs
    runtime.focused = focused
    for _, identifier in ipairs(surfaceNames) do syncInstances(identifier) end
    if runtime.environment.onOutputsChanged then runtime.environment.onOutputsChanged() end
  end
  local common = {
    initial = { phase = "idle" },
    active = function(state)
      return state.phase == "listening" or state.phase == "transcribing" or state.phase == "thinking"
        or state.phase == "working" or state.phase == "speaking"
    end,
    openChat = function() end,
    reactor = function(state, elapsed, size, transparent)
      return { kind = "reactor", state = state, elapsed = elapsed, size = size, transparent = transparent }
    end,
  }
  local native = {
    expandPath = function(value) return value end,
    pluginDir = function() return "/mock/jarvis" end,
    getConfig = function(key) return runtime.config[key] end,
    focusedOutputName = function() return runtime.focused end,
    outputs = function() return runtime.outputs end,
    setUpdateInterval = function(value) runtime.interval = value end,
    notifyError = function(title, body)
      table.insert(runtime.notifications, { title = title, body = body })
    end,
    readFileAsync = function(_, callback)
      callback("mock status " .. tostring(runtime.response))
      return true
    end,
    runAsync = function(arguments, callback)
      runtime.lastCommand = arguments
      callback({ stdout = "mock response", exitCode = 0 })
      return true
    end,
    json = { decode = function() return runtime.response end },
    state = {
      get = function(key) return runtime.values[key] end,
      set = function(key, value)
        runtime.values[key] = value
        if runtime.watchers[key] then runtime.watchers[key](value) end
      end,
      watch = function(key, callback) runtime.watchers[key] = callback end,
    },
    layer = {
      configure = function(identifier, values)
        local configured = runtime.configurations[identifier] or {}
        local previousOutput = configured.output or "focused"
        for key, value in pairs(values) do configured[key] = value end
        runtime.configurations[identifier] = configured
        if runtime.visibility[identifier] then
          if (configured.output or "focused") ~= previousOutput then runtime.layerFocus[identifier] = preferredOutput() end
          syncInstances(identifier)
        end
        table.insert(runtime.events, { action = "configure", identifier = identifier, values = values })
      end,
      show = function(identifier)
        if not runtime.visibility[identifier] then
          runtime.visibility[identifier] = true
          runtime.layerFocus[identifier] = preferredOutput()
          syncInstances(identifier)
        end
        table.insert(runtime.events, { action = "show", identifier = identifier })
      end,
      hide = function(identifier)
        runtime.visibility[identifier] = false
        runtime.layerFocus[identifier] = nil
        runtime.instances[identifier] = {}
        table.insert(runtime.events, { action = "hide", identifier = identifier })
      end,
    },
  }
  local mathematics = setmetatable({ clamp = function(value, minimum, maximum)
    return math.max(minimum, math.min(maximum, value))
  end }, { __index = math })
  runtime.environment = setmetatable({
    noctalia = native,
    math = mathematics,
    require = function(name)
      if name == "./common.luau" then return common end
      if name == "./layout.luau" then return Layout end
      error("Unexpected module: " .. name)
    end,
    ui = { column = function(properties, children) return { kind = "column", properties = properties, children = children } end },
    layer = {
      render = function(tree) table.insert(runtime.renders, tree) end,
      setNeedsFrameTick = function(value) runtime.needsFrameTick = value end,
    },
  }, { __index = _G })
  return runtime
end

local function deferredBridge()
  local runtime = mockedRuntime()
  runtime.pendingReads = {}
  runtime.pendingRequests = {}
  runtime.decoded = {}
  local native = runtime.environment.noctalia
  native.readFileAsync = function(_, callback)
    table.insert(runtime.pendingReads, callback)
    return true
  end
  native.runAsync = function(arguments, callback)
    runtime.lastCommand = arguments
    table.insert(runtime.pendingRequests, callback)
    return true
  end
  native.json.decode = function(raw) return runtime.decoded[raw] end
  runtime.finishRead = function(raw, state)
    runtime.decoded[raw] = state
    assert(table.remove(runtime.pendingReads, 1), "missing file read")(raw)
  end
  runtime.finishRequest = function(raw, state, result)
    runtime.decoded[raw] = state
    result = result or { exitCode = 0 }
    result.stdout = raw
    assert(table.remove(runtime.pendingRequests, 1), "missing request")(result)
  end
  loadLuau("service.luau", runtime.environment)
  return runtime
end

local function assertPlacement(runtime)
  local layout = assert(runtime.values["dashboard-layout"])
  for _, identifier in ipairs(surfaceNames) do
    local configured = assert(runtime.configurations[identifier], "not configured: " .. identifier)
    local bounds = layout.surfaces[identifier]
    local anchors = {}
    for _, anchor in ipairs(configured.anchors or {}) do anchors[anchor] = true end
    assert(anchors.top and anchors.left, identifier .. " has ignored margins without top/left anchors")
    assert(not anchors.right and not anchors.bottom, identifier .. " must not stretch across opposite anchors")
    equal(configured.width, bounds.width, identifier .. " width")
    equal(configured.height, bounds.height, identifier .. " height")
    equal(configured.margins.left, bounds.x, identifier .. " left")
    equal(configured.margins.top, bounds.y, identifier .. " top")
    equal(configured.exclusiveZone, -1, identifier .. " exclusive zone")
    equal(configured.keyboard, "none", identifier .. " keyboard")
    equal(configured.clickThrough, identifier == "dashboard-backdrop", identifier .. " input routing")
  end
end

local function assertInstances(runtime, output, mode)
  local count = 0
  for _, identifier in ipairs(surfaceNames) do
    local instances = runtime.instances[identifier] or {}
    local visible = mode ~= "hidden" and (mode ~= "icon" or identifier == "hud")
    equal(runtime.visibility[identifier], visible, identifier .. " desired visibility")
    local expected = visible and output and 1 or 0
    equal(#instances, expected, identifier .. " native instance count")
    if expected == 1 then equal(instances[1], output, identifier .. " output identity") end
    count = count + #instances
  end
  equal(count, output and (mode == "hidden" and 0 or mode == "icon" and 1 or 8) or 0, "total native surfaces")
end

test("native mock retains stale focused identity until target is rebound", function()
  local runtime = mockedRuntime()
  local native = runtime.environment.noctalia
  native.layer.show("hud")
  equal(runtime.instances.hud[1], runtime.outputs[2])
  runtime.changeOutputs({}, nil)
  equal(runtime.visibility.hud, true)
  local replacement = { name = "DP-1", width = 1920, height = 1080 }
  runtime.changeOutputs({ replacement }, "DP-1")
  native.layer.show("hud")
  equal(#runtime.instances.hud, 0, "repeated show must not recapture focused output")
  native.layer.configure("hud", { output = "DP-1" })
  equal(runtime.instances.hud[1], replacement, "configure must sync an already-shown layer")
  local secondReplacement = { name = "DP-1", width = 1920, height = 1080 }
  runtime.changeOutputs({ secondReplacement }, "DP-1")
  equal(runtime.instances.hud[1], secondReplacement, "connector target must follow replacement identity")
end)

test("service anchors every configured surface and uses focused output", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  assertPlacement(runtime)
  equal(runtime.values["dashboard-visible"], true)
  equal(runtime.values["dashboard-layout"].fullWidth, 1920 - 96)
  local core = runtime.values["dashboard-layout"].surfaces.hud
  equal(core.x + core.width / 2, 960)
  equal(core.y + core.height / 2, 540)
  local shown = {}
  for _, event in ipairs(runtime.events) do
    if event.action == "show" then table.insert(shown, event.identifier) end
  end
  equal(#shown, #surfaceNames)
  equal(shown[1], "dashboard-backdrop")
  equal(shown[#shown], "hud")
  for _, identifier in ipairs(surfaceNames) do equal(runtime.visibility[identifier], true) end
  assertInstances(runtime, runtime.outputs[2])
  for _, identifier in ipairs(surfaceNames) do equal(runtime.configurations[identifier].output, "DP-1", identifier) end
end)

test("output change recomputes geometry instead of retaining old margins", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  runtime.focused = "DP-2"
  runtime.environment.onOutputsChanged()
  assertPlacement(runtime)
  equal(runtime.values["dashboard-layout"].compact, true)
  local core = runtime.values["dashboard-layout"].surfaces.hud
  equal(core.x + core.width / 2, 400)
  equal(core.y + core.height / 2, 300)
end)

test("no outputs uses safe default dimensions without a fabricated connector", function()
  local runtime = mockedRuntime()
  runtime.outputs = {}
  loadLuau("service.luau", runtime.environment)
  assertPlacement(runtime)
  local core = runtime.values["dashboard-layout"].surfaces.hud
  equal(core.x + core.width / 2, 960)
  equal(core.y + core.height / 2, 540)
  assertInstances(runtime, nil)
  for _, identifier in ipairs(surfaceNames) do equal(runtime.configurations[identifier].output, nil, identifier) end
end)

test("same-name monitor reconnection restores every layer to new output identities", function()
  local runtime = mockedRuntime()
  local original = { name = "DP-1", width = 3413, height = 960 }
  runtime.outputs = { original }
  loadLuau("service.luau", runtime.environment)
  assertInstances(runtime, original)
  for cycle = 1, 3 do
    runtime.changeOutputs({}, "DP-1")
    assertInstances(runtime, nil)
    equal(runtime.values["dashboard-visible"], true)
    equal(runtime.values["globe-visible"], true)
    local replacement = { name = "DP-1", width = 3413, height = 960 }
    assert(replacement ~= original)
    runtime.changeOutputs({ replacement }, "DP-1")
    assertInstances(runtime, replacement)
    assertPlacement(runtime)
    equal(runtime.values["dashboard-layout"].fullWidth, 3413 - 96, "reconnect " .. cycle)
  end
end)

test("disconnected monitor falls back to a different current connector", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  local remaining = runtime.outputs[1]
  runtime.changeOutputs({ remaining }, "DP-1")
  assertInstances(runtime, remaining)
  assertPlacement(runtime)
  for _, identifier in ipairs(surfaceNames) do equal(runtime.configurations[identifier].output, "DP-2", identifier) end
  local core = runtime.values["dashboard-layout"].surfaces.hud
  equal(core.x + core.width / 2, 400)
  equal(core.y + core.height / 2, 300)
end)

test("stale and missing focus use first current output for binding and geometry", function()
  for _, focus in ipairs({ "missing-connector", false }) do
    local runtime = mockedRuntime()
    runtime.focused = focus or nil
    runtime.outputs[1].x = 1920
    runtime.outputs[1].y = 1080
    loadLuau("service.luau", runtime.environment)
    assertInstances(runtime, runtime.outputs[1])
    assertPlacement(runtime)
    for _, identifier in ipairs(surfaceNames) do equal(runtime.configurations[identifier].output, "DP-2", identifier) end
    local core = runtime.values["dashboard-layout"].surfaces.hud
    equal(core.x + core.width / 2, 400, "output-local horizontal center")
    equal(core.y + core.height / 2, 300, "output-local vertical center")
  end
end)

test("visibility preferences survive no outputs and same-name reconnect", function()
  for _, mode in ipairs({ "full", "hidden", "icon", "dashboard-disabled" }) do
    local runtime = mockedRuntime()
    runtime.config.appearance = mode == "icon" and "icon" or "full"
    runtime.config.dashboard_visible = mode ~= "dashboard-disabled"
    loadLuau("service.luau", runtime.environment)
    if mode == "hidden" then runtime.environment.onIpc("hide-widget") end
    local expectedMode = mode == "dashboard-disabled" and "icon" or mode
    local savedShown = runtime.values["widget-shown"]
    for cycle = 1, 2 do
      runtime.changeOutputs({}, nil)
      assertInstances(runtime, nil, expectedMode)
      equal(runtime.values["widget-shown"], savedShown)
      equal(runtime.values["dashboard-visible"], mode == "full")
      equal(runtime.values["globe-visible"], mode == "full")
      runtime.events = {}
      local replacement = { name = "DP-1", width = 1920, height = 1080 }
      runtime.changeOutputs({ replacement }, "DP-1")
      assertInstances(runtime, replacement, expectedMode)
      equal(runtime.values["widget-shown"], savedShown)
      equal(runtime.config.appearance, mode == "icon" and "icon" or "full")
      equal(runtime.config.dashboard_visible, mode ~= "dashboard-disabled")
      for _, event in ipairs(runtime.events) do
        if mode == "hidden" then assert(event.action ~= "show", "reconnect must not flash hidden surfaces") end
        if expectedMode == "icon" and event.action == "show" then equal(event.identifier, "hud") end
      end
    end
  end
end)

test("active core retains top layer while restored dashboard stays bottom", function()
  for _, phase in ipairs({ "thinking", "speaking", "confirming" }) do
    local runtime = mockedRuntime()
    loadLuau("service.luau", runtime.environment)
    runtime.response = { phase = phase }
    runtime.environment.onIpc("status")
    runtime.changeOutputs({}, nil)
    local replacement = { name = "HDMI-A-1", width = 1600, height = 1000 }
    runtime.changeOutputs({ replacement }, "HDMI-A-1")
    assertInstances(runtime, replacement)
    for _, identifier in ipairs(surfaceNames) do
      equal(runtime.configurations[identifier].layer, identifier == "hud" and "top" or "bottom", identifier)
    end
    assertPlacement(runtime)
  end
end)

test("only reactor rises during activity and approval", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  for _, phase in ipairs({ "listening", "transcribing", "thinking", "working", "speaking", "confirming", "idle", "error" }) do
    runtime.response = { phase = phase }
    runtime.environment.onIpc("status")
    equal(runtime.configurations.hud.layer, (phase == "idle" or phase == "error") and "bottom" or "top", phase)
    for _, identifier in ipairs(surfaceNames) do
      if identifier ~= "hud" then equal(runtime.configurations[identifier].layer, "bottom", identifier) end
    end
    assertPlacement(runtime)
  end
end)

test("late idle command response cannot replace a newer active file status", function()
  for _, phase in ipairs({ "listening", "transcribing" }) do
    local runtime = deferredBridge()
    runtime.finishRead("idle file", { phase = "idle", updated_at = 100 })
    runtime.environment.onIpc("status")
    runtime.environment.update()
    local current = { phase = phase, updated_at = 101 }
    runtime.finishRead("active file", current)
    equal(runtime.configurations.hud.layer, "top")
    runtime.finishRequest("old reply", { phase = "idle", updated_at = 100 })
    equal(runtime.values.status, current)
    equal(runtime.configurations.hud.layer, "top")
    runtime.finishRead("active file", current)
    equal(runtime.values.status, current)
    equal(runtime.configurations.hud.layer, "top")
  end
end)

test("command completion during a pending poll waits for authoritative file status", function()
  local runtime = deferredBridge()
  local initial = { phase = "idle" }
  runtime.finishRead("idle file", initial)
  runtime.environment.onIpc("listen")
  runtime.environment.update()
  runtime.finishRequest("listening reply", { phase = "listening" })
  equal(#runtime.pendingReads, 1)
  equal(runtime.values.status, initial)
  runtime.finishRead("idle file", initial)
  equal(runtime.values.status, initial)
  runtime.environment.update()
  local current = { phase = "listening" }
  runtime.finishRead("listening file", current)
  equal(runtime.values.status, current)
  equal(runtime.configurations.hud.layer, "top")
end)

test("successful account and login callbacks refresh all state from the file", function()
  for _, action in ipairs({ "accounts", "login" }) do
    local runtime = deferredBridge()
    local initial = { phase = "idle" }
    runtime.finishRead("initial file", initial)
    runtime.environment.onIpc(action, "openai")
    runtime.finishRequest("command reply", { status = { phase = "thinking", auth_notice = "stale notice" } })
    equal(runtime.values.status, initial)
    local current = { phase = "idle", accounts = { openai = { authenticated = true } }, auth_notice = "current notice" }
    runtime.finishRead("current file", current)
    equal(runtime.values.status, current)
    equal(runtime.values.status.accounts.openai.authenticated, true)
    equal(runtime.values.status.auth_notice, "current notice")
  end
end)

test("current command errors remain visible and unchanged file status can recover", function()
  for _, failure in ipairs({
    { decoded = { request_error = "Request rejected" }, result = { exitCode = 0 }, message = "Request rejected" },
    { decoded = {}, result = { exitCode = 1, stderr = "Client failed" }, message = "Client failed" },
    { decoded = {}, result = { exitCode = 1, timedOut = true }, message = "J.A.R.V.I.S did not respond. Check the assistant service." },
  }) do
    local runtime = deferredBridge()
    local initial = { phase = "idle", error = "" }
    runtime.finishRead("same file", initial)
    runtime.environment.onIpc("status")
    runtime.finishRequest("failed reply", failure.decoded, failure.result)
    equal(runtime.values.status.phase, "error")
    equal(runtime.values.status.error, failure.message)
    equal(#runtime.notifications, 1)
    equal(runtime.notifications[1].title, "J.A.R.V.I.S")
    equal(runtime.notifications[1].body, failure.message)
    equal(initial.phase, "idle", "error display must not mutate the authoritative snapshot")
    equal(initial.error, "")
    runtime.environment.update()
    runtime.finishRead("same file", initial)
    equal(runtime.values.status, initial)
    equal(runtime.values.status.error, "")
    equal(#runtime.notifications, 1)
  end
end)

test("late command errors cannot overwrite a newer polled active phase", function()
  for _, failure in ipairs({
    { decoded = { request_error = "Old rejection" }, result = { exitCode = 0 } },
    { decoded = {}, result = { exitCode = 1, stderr = "Old failure" } },
  }) do
    local runtime = deferredBridge()
    runtime.finishRead("idle file", { phase = "idle" })
    runtime.environment.onIpc("status")
    runtime.environment.update()
    local current = { phase = "transcribing", error = "" }
    runtime.finishRead("active file", current)
    runtime.finishRequest("failed reply", failure.decoded, failure.result)
    equal(runtime.values.status, current)
    equal(#runtime.notifications, 0)
    equal(runtime.configurations.hud.layer, "top")
    runtime.environment.update()
    runtime.finishRead("active file", current)
    equal(runtime.values.status, current)
  end
end)

test("failed client launch reports an error without blocking later file polls", function()
  local runtime = deferredBridge()
  local initial = { phase = "idle", error = "" }
  runtime.finishRead("same file", initial)
  runtime.environment.noctalia.runAsync = function() return false end
  runtime.environment.onIpc("status")
  equal(runtime.values.status.phase, "error")
  assert(runtime.values.status.error:match("Could not start"))
  equal(#runtime.notifications, 1)
  runtime.environment.update()
  runtime.finishRead("same file", initial)
  equal(runtime.values.status, initial)
end)

test("backend restart and backwards timestamps do not prevent authoritative recovery", function()
  local runtime = deferredBridge()
  runtime.finishRead("old process file", { phase = "transcribing", updated_at = 200 })
  runtime.environment.onIpc("status")
  runtime.environment.update()
  local restarted = { phase = "idle", updated_at = 1 }
  runtime.finishRead("new process file", restarted)
  equal(runtime.values.status, restarted)
  equal(runtime.configurations.hud.layer, "bottom")
  runtime.finishRequest("old process reply", { phase = "transcribing", updated_at = 200 })
  runtime.finishRead("new process file", restarted)
  equal(runtime.values.status, restarted)
  equal(runtime.configurations.hud.layer, "bottom")
end)

test("hidden and icon-only modes hide every dashboard surface", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  runtime.environment.onIpc("hide-widget")
  equal(runtime.values["dashboard-visible"], false)
  for _, identifier in ipairs(surfaceNames) do equal(runtime.visibility[identifier], false) end
  runtime.environment.onIpc("show-widget")
  equal(runtime.values["dashboard-visible"], true)
  for _, identifier in ipairs(surfaceNames) do equal(runtime.visibility[identifier], true) end
  for _, setting in ipairs({ "appearance", "dashboard_visible" }) do
    runtime.config.appearance = setting == "appearance" and "icon" or "dashboard"
    runtime.config.dashboard_visible = setting ~= "dashboard_visible"
    runtime.environment.onOutputsChanged()
    equal(runtime.values["dashboard-visible"], false)
    equal(runtime.visibility.hud, true)
    for _, identifier in ipairs(surfaceNames) do
      if identifier ~= "hud" then equal(runtime.visibility[identifier], false, identifier) end
    end
  end
end)

test("reactor renders fitted dimensions and cannot overwrite surface placement", function()
  local runtime = mockedRuntime()
  runtime.values["dashboard-layout"] = Layout.compute(800, 600, 480, true)
  loadLuau("layer.luau", runtime.environment)
  local fittedSize = runtime.values["dashboard-layout"].iconSize
  local tree = runtime.renders[#runtime.renders]
  equal(tree.kind, "column")
  equal(tree.properties.width, fittedSize)
  equal(tree.properties.height, fittedSize)
  equal(#tree.children, 1)
  equal(tree.children[1].kind, "reactor")
  equal(tree.children[1].size, fittedSize - 4)
  equal(tree.children[1].transparent, true)
  equal(runtime.needsFrameTick, true)
  equal(next(runtime.configurations), nil)
  runtime.environment.noctalia.state.set("dashboard-layout", { iconSize = 120 })
  tree = runtime.renders[#runtime.renders]
  equal(tree.properties.width, 120)
  equal(tree.children[1].size, 116)
  runtime.environment.noctalia.state.set("status", { phase = "thinking" })
  runtime.environment.onFrameTick(100)
  equal(runtime.renders[#runtime.renders].children[1].state.phase, "thinking")
  equal(next(runtime.configurations), nil)
end)

test("hot reload preserves explicit hidden and shown widget state", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  equal(runtime.values["widget-shown"], nil)
  for _, shown in ipairs({ false, true, false }) do
    runtime.environment.onIpc(shown and "show-widget" or "hide-widget")
    equal(runtime.values["widget-shown"], shown)
    runtime.events = {}
    loadLuau("service.luau", runtime.environment)
    equal(runtime.values["widget-shown"], shown)
    equal(runtime.values["dashboard-visible"], shown)
    equal(runtime.values["globe-visible"], shown)
    for _, identifier in ipairs(surfaceNames) do equal(runtime.visibility[identifier], shown, identifier) end
    for _, event in ipairs(runtime.events) do
      if not shown then assert(event.action ~= "show", "Reload must not flash a hidden surface") end
    end
  end
end)

test("hot reload retains appearance and dashboard preferences", function()
  for _, config in ipairs({ { appearance = "icon", icon_size = 120, dashboard_visible = true },
                           { appearance = "full", icon_size = 240, dashboard_visible = false } }) do
    local runtime = mockedRuntime(config)
    loadLuau("service.luau", runtime.environment)
    runtime.environment.onIpc("show-widget")
    loadLuau("service.luau", runtime.environment)
    equal(runtime.visibility.hud, true)
    equal(runtime.values["dashboard-visible"], false)
    for _, identifier in ipairs(surfaceNames) do
      if identifier ~= "hud" then equal(runtime.visibility[identifier], false, identifier) end
    end
    equal(runtime.config, config)
    equal(runtime.values["dashboard-layout"].iconSize, config.icon_size)
  end
end)

test("sidebar radio stays bottom and fits narrower outputs", function()
  local runtime = mockedRuntime()
  runtime.outputs[2] = { name = "DP-1", width = 3413, height = 960 }
  loadLuau("service.luau", runtime.environment)
  equal(runtime.visibility["dashboard-globe"], true)
  equal(runtime.values["globe-visible"], true)
  runtime.response = { phase = "thinking" }
  runtime.environment.onIpc("status")
  equal(runtime.configurations["dashboard-globe"].layer, "bottom")
  equal(runtime.configurations.hud.layer, "top")
  runtime.focused = "DP-2"
  runtime.environment.onOutputsChanged()
  equal(runtime.visibility["dashboard-globe"], true)
  equal(runtime.values["globe-visible"], true)
  equal(runtime.configurations["dashboard-globe"].width, 180)
  equal(runtime.configurations["dashboard-globe"].layer, "bottom")
end)

test("messaging commands preserve exact payload through the native bridge", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  for _, action in ipairs({ "messaging-prepare", "messaging-chats" }) do
    local payload = '{"account_id":"saved","text":"Hello\\nworld"}'
    runtime.watchers.command({ action = action, text = payload })
    equal(runtime.lastCommand[4], action)
    equal(runtime.lastCommand[5], payload)
  end
  for _, provider in ipairs({ "gmail", "outlook", "teams", "beeper" }) do
    runtime.watchers.command({ action = "messaging-connect", text = provider })
    equal(runtime.lastCommand[5], provider)
  end
  local previous = runtime.lastCommand
  runtime.watchers.command({ action = "messaging-connect", text = "unsupported" })
  equal(runtime.lastCommand, previous)
  runtime.watchers.command({ action = "messaging-send", text = "bypass" })
  equal(runtime.lastCommand, previous)
end)

test("system access bridge accepts only the supported permission modes", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  for _, mode in ipairs({ "off", "approve", "sudo" }) do
    runtime.watchers.command({ action = "set-system-access", text = mode })
    equal(runtime.lastCommand[4], "set-system-access")
    equal(runtime.lastCommand[5], mode)
  end
  for _, mode in ipairs({ "never", "auto", "SUDO", "", true, {} }) do
    local previous = runtime.lastCommand
    runtime.watchers.command({ action = "set-system-access", text = mode })
    equal(runtime.lastCommand, previous)
  end
end)

test("sensitivity bridge forwards only bounded numeric strings", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  for _, value in ipairs({ "0", "50", "75", "100" }) do
    runtime.watchers.command({ action = "set-wake-sensitivity", text = value })
    equal(runtime.lastCommand[4], "set-wake-sensitivity")
    equal(runtime.lastCommand[5], value)
  end
  for _, value in ipairs({ "", "-1", "101", "50.5", "NaN", "50; echo test", true, 50, {} }) do
    local previous = runtime.lastCommand
    runtime.watchers.command({ action = "set-wake-sensitivity", text = value })
    equal(runtime.lastCommand, previous)
  end
end)

test("name bridge preserves unicode and empty values as one argv without evaluation", function()
  local runtime = mockedRuntime()
  loadLuau("service.luau", runtime.environment)
  for _, value in ipairs({ "", "Captain", "Élodie O'Neill", 'Alex "Ace"', "$(not-a-command)" }) do
    runtime.watchers.command({ action = "set-preferred-name", text = value })
    equal(#runtime.lastCommand, 5)
    equal(runtime.lastCommand[4], "set-preferred-name")
    equal(runtime.lastCommand[5], value)
  end
  for _, value in ipairs({ "a\nb", "a\tb", "a\0b", string.rep("a", 241), true, 50, {} }) do
    local previous = runtime.lastCommand
    runtime.watchers.command({ action = "set-preferred-name", text = value })
    equal(runtime.lastCommand, previous)
  end
end)

io.write(string.format("UI tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

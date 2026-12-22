local directory = arg[0]:match("^(.*[/\\])") or "./"
local passed = 0
local failed = 0

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then passed = passed + 1 else failed = failed + 1; io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n") end
end

local function runtime(initial)
  local instance = { values = { status = initial or { phase = "idle", model = "", provider_id = "openai" } }, watchers = {}, commands = {}, callbacks = {} }
  local environment = setmetatable({
    ui = setmetatable({}, { __index = function(_, name)
      return function(properties, children) return { kind = name, props = properties, children = children or {} } end
    end }),
    noctalia = {
      getConfig = function() return nil end,
      setUpdateInterval = function() end,
      pluginDir = function() return "/mock/jarvis" end,
      nowMs = function() return 100 end,
      openSettings = function() end,
      togglePanel = function(identifier) instance.openedPanel = identifier end,
      runAsync = function(arguments, callback, timeout)
        table.insert(instance.commands, { arguments = arguments, timeout = timeout })
        table.insert(instance.callbacks, callback)
        return instance.launchResult ~= false
      end,
      json = { decode = function()
        if instance.invalidJson then error("invalid JSON") end
        return instance.response
      end },
      state = {
        get = function(key) return instance.values[key] end,
        set = function(key, value) instance.values[key] = value end,
        watch = function(key, callback) instance.watchers[key] = callback end,
      },
    },
    panel = { render = function(tree) instance.tree = tree end, close = function() end },
  }, { __index = _G })
  local common = assert(loadfile(directory .. "common.luau", "t", environment))()
  environment.require = function(name) assert(name == "./common.luau"); return common end
  local handle = assert(io.open(directory .. "settings.luau"))
  local source = handle:read("a")
  handle:close()
  source = source:gsub("([%a_][%w_]*)%s*%+=%s*([^\r\n]+)", "%1 = %1 + %2")
  assert(load(source, "settings.luau", "t", environment))()
  environment.onOpen()
  instance.environment = environment
  function instance.find(key)
    local found = nil
    local function visit(node)
      if node.props.key == key or node.props.text == key then found = node end
      for _, child in ipairs(node.children) do visit(child) end
    end
    visit(instance.tree)
    return found
  end
  function instance.complete(response, result)
    instance.response = response
    instance.callbacks[#instance.callbacks](result or { stdout = "JSON", exitCode = response.ok and 0 or 1 })
  end
  return instance
end

test("opening settings never performs maintenance", function()
  local instance = runtime()
  assert(instance.find("Maintenance"))
  assert(instance.find("Restart JARVIS") and instance.find("Reload widget"))
  assert(#instance.commands == 0)
end)

test("messaging account entry opens its separate panel without setup or sends", function()
  local instance = runtime()
  instance.find("messaging-accounts").props.onClick()
  assert(instance.openedPanel == "eugene/jarvis:messaging")
  assert(#instance.commands == 0)
  assert(instance.values.command.action == "accounts")
end)

test("idle restart uses fixed direct argv and sufficient native timeout", function()
  local instance = runtime()
  instance.find("restart-jarvis").props.onClick()
  assert(#instance.commands == 1)
  local command = instance.commands[1]
  assert(#command.arguments == 3 and command.arguments[1] == "/usr/bin/python3")
  assert(command.arguments[2] == "/mock/jarvis/runtime_control.py" and command.arguments[3] == "restart")
  assert(command.timeout == 60000)
  assert(instance.find("restart-jarvis").props.enabled == false)
  instance.complete({ ok = true, action = "restart", state = "ready", message = "Ready" })
  assert(instance.find("runtime-notice").props.text == "Ready")
  assert(instance.find("restart-jarvis").props.enabled == true)
end)

test("busy restart needs separate explicit interruption confirmation", function()
  local instance = runtime({ phase = "working" })
  instance.find("restart-jarvis").props.onClick()
  assert(#instance.commands == 0)
  assert(instance.find("Restart and interrupt"))
  instance.watchers.status({ phase = "thinking" })
  assert(#instance.commands == 0)
  instance.find("runtime-confirm").props.onClick()
  assert(#instance.commands == 1 and instance.commands[1].arguments[4] == "--confirm-busy")
end)

test("pending approval guards widget reload and cancellation sends nothing", function()
  local instance = runtime({ phase = "idle", pending = { approval_id = "approval" } })
  instance.find("reload-widget").props.onClick()
  assert(instance.find("Reload widget now"))
  assert(#instance.commands == 0)
  instance.find("runtime-cancel").props.onClick()
  assert(instance.find("runtime-confirmation") == nil and #instance.commands == 0)
end)

test("authoritative exit-one backend response displays second confirmation", function()
  local instance = runtime()
  instance.find("reload-widget").props.onClick()
  instance.complete({ ok = false, action = "reload", state = "confirmation_required", requires_confirmation = true, error = "Busy now" })
  assert(instance.find("runtime-confirmation"))
  assert(instance.find("runtime-notice").props.text == "Busy now")
  instance.find("runtime-confirm").props.onClick()
  assert(#instance.commands == 2)
  assert(instance.commands[2].arguments[3] == "reload" and instance.commands[2].arguments[4] == "--confirm-busy")
end)

test("unverified responses never prompt or retry automatically", function()
  for _, result in ipairs({
    { stdout = "JSON", exitCode = 0, timedOut = true },
    { stdout = "JSON", exitCode = 0, stdoutTruncated = true },
    { stdout = "JSON", exitCode = 0 },
  }) do
    local instance = runtime()
    instance.find("restart-jarvis").props.onClick()
    instance.complete({ ok = true, action = "unrelated", state = "ready" }, result)
    assert(instance.find("runtime-confirmation") == nil)
    assert(#instance.commands == 1)
    assert(instance.find("runtime-notice").props.text:find("could not be verified", 1, true))
  end
end)

test("launch failure and invalid JSON fail without automatic retries", function()
  local instance = runtime()
  instance.launchResult = false
  instance.find("restart-jarvis").props.onClick()
  assert(instance.find("runtime-notice").props.text:find("Could not launch", 1, true))
  assert(#instance.commands == 1)
  instance.launchResult = true
  instance.invalidJson = true
  instance.find("restart-jarvis").props.onClick()
  instance.complete({ ok = true }, { stdout = "not JSON", exitCode = 0 })
  assert(instance.find("runtime-notice").props.text:find("could not be verified", 1, true))
  assert(#instance.commands == 2)
end)

test("close clears interruption confirmation without performing action", function()
  local instance = runtime({ phase = "confirming" })
  instance.find("restart-jarvis").props.onClick()
  instance.environment.onClose()
  instance.environment.onOpen()
  assert(instance.find("runtime-confirmation") == nil and #instance.commands == 0)
end)

test("state refresh preserves model draft while maintenance is available", function()
  local instance = runtime()
  instance.find("model-id-0").props.onChange("custom-model")
  instance.watchers.status({ phase = "idle", provider_id = "openai", model = "", wake_listening = true })
  assert(instance.find("model-id-0").props.value == "custom-model")
end)

test("system access mode selection is explicit and preserves the disabled choice", function()
  local instance = runtime({ phase = "idle", system_access_enabled = true, system_access_mode = "sudo" })
  local control = instance.find("system-approval-mode")
  assert(control.props.selectedIndex == 1 and control.props.enabled == true)
  control.props.onChange(0)
  assert(instance.values.command.action == "set-system-access" and instance.values.command.text == "approve")
  control.props.onChange("1")
  assert(instance.values.command.text == "sudo")
  local previous = instance.values.command
  control.props.onChange(2)
  assert(instance.values.command == previous)
  instance.find("system-access-toggle").props.onChange("false")
  assert(instance.values.command.text == "off")
  instance.watchers.status({ phase = "idle", system_access_enabled = false, system_access_mode = "sudo" })
  assert(instance.find("system-approval-mode").props.enabled == false)
  assert(instance.find("system-approval-mode").props.selectedIndex == 1)
  instance.find("system-access-toggle").props.onChange("true")
  assert(instance.values.command.text == "sudo")
end)

test("approval mode defaults to review and cannot be changed while busy", function()
  local instance = runtime({ phase = "idle", system_access_enabled = true })
  assert(instance.find("system-approval-mode").props.selectedIndex == 0)
  for _, phase in ipairs({ "thinking", "working", "speaking", "listening", "confirming" }) do
    instance.watchers.status({ phase = phase, system_access_enabled = true, system_access_mode = "sudo" })
    assert(instance.find("system-approval-mode").props.enabled == false)
    assert(instance.find("system-access-toggle").props.enabled == true)
  end
end)

test("voice settings show saved values without sending changes while rendering", function()
  local instance = runtime({ phase = "idle", wake_sensitivity = 75, preferred_name = "Captain" })
  local slider = instance.find("wake-sensitivity")
  assert(slider.kind == "slider" and slider.props.value == 75)
  assert(slider.props.min == 0 and slider.props.max == 100 and slider.props.step == 1)
  assert(instance.find("wake-sensitivity-value").props.text == "75 / 100 · 2× input")
  assert(instance.find("wake-sensitivity-help").props.text:find("above 50 also make wake detection more sensitive", 1, true))
  assert(instance.find("wake-sensitivity-help").props.text:find("Hey Jarvis address verification is still required", 1, true))
  assert(instance.find("preferred-name-0").props.value == "Captain")
  assert(instance.values.command.action == "accounts")
end)

test("sensitivity slider keeps draft through status updates and saves only on release", function()
  local instance = runtime()
  local previous = instance.values.command
  instance.find("wake-sensitivity").props.onChange("83")
  assert(instance.values.command == previous)
  assert(instance.find("wake-sensitivity").props.value == 83)
  instance.watchers.status({ phase = "idle", wake_sensitivity = 50, wake_listening = true })
  assert(instance.find("wake-sensitivity").props.value == 83)
  instance.find("wake-sensitivity").props.onDragEnd()
  assert(instance.values.command.action == "set-wake-sensitivity" and instance.values.command.text == "83")
  instance.watchers.status({ phase = "idle", wake_sensitivity = 83 })
  assert(instance.find("wake-sensitivity").props.value == 83)
  instance.find("reset-wake-sensitivity").props.onClick()
  assert(instance.values.command.action == "set-wake-sensitivity" and instance.values.command.text == "50")
  assert(instance.find("wake-sensitivity").props.value == 50)
end)

test("sensitivity control bounds values and supports keyboard completion while busy", function()
  local instance = runtime({ phase = "speaking", wake_sensitivity = 50 })
  local previous = instance.values.command
  for _, value in ipairs({ "", "NaN", "-1", "101", math.huge }) do
    instance.find("wake-sensitivity").props.onChange(value)
    instance.find("wake-sensitivity").props.onDragEnd()
    assert(instance.find("wake-sensitivity").props.value == 50)
    assert(instance.values.command == previous)
  end
  instance.find("wake-sensitivity").props.onChange("60.2")
  instance.find("wake-sensitivity").props.onDragEnd()
  assert(instance.values.command.text == "60")
  assert(instance.values.command.action == "set-wake-sensitivity")
end)

test("incoming sensitivity changes do not move the slider during a drag", function()
  local instance = runtime({ phase = "idle", wake_sensitivity = 50 })
  instance.find("wake-sensitivity").props.onChange("80")
  instance.watchers.status({ phase = "idle", wake_sensitivity = 60 })
  assert(instance.find("wake-sensitivity").props.value == 80)
  instance.find("wake-sensitivity").props.onDragEnd()
  assert(instance.values.command.text == "80")
end)

test("preferred name draft survives status refresh and applies only explicitly", function()
  local instance = runtime()
  local previous = instance.values.command
  instance.find("preferred-name-0").props.onChange("  Élodie  ")
  instance.watchers.status({ phase = "idle", wake_listening = true })
  assert(instance.find("preferred-name-0").props.value == "  Élodie  ")
  assert(instance.values.command == previous)
  instance.find("apply-preferred-name").props.onClick()
  assert(instance.values.command.action == "set-preferred-name" and instance.values.command.text == "Élodie")
  instance.watchers.status({ phase = "idle", preferred_name = "Élodie" })
  assert(instance.find("preferred-name-1").props.value == "Élodie")
  instance.find("preferred-name-1").props.onSubmit("Captain")
  assert(instance.values.command.text == "Captain")
end)

test("preferred name can be cleared and remains separate from provider and model", function()
  local instance = runtime({ phase = "idle", preferred_name = "Captain", provider_id = "openai" })
  instance.find("preferred-name-0").props.onChange("")
  instance.watchers.status({ phase = "idle", preferred_name = "Captain", provider_id = "google", model = "pro" })
  assert(instance.find("preferred-name-0").props.value == "")
  instance.find("apply-preferred-name").props.onClick()
  assert(instance.values.command.action == "set-preferred-name" and instance.values.command.text == "")
  instance.watchers.status({ phase = "idle", preferred_name = "", provider_id = "google", model = "pro" })
  assert(instance.find("preferred-name-1").props.value == "")
end)

io.write(string.format("Settings tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

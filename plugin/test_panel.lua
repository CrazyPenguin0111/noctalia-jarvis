local directory = arg[0]:match("^(.*[/\\])") or "./"
local passed = 0
local failed = 0

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then passed = passed + 1 else failed = failed + 1; io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n") end
end

local function runtime(initial)
  local instance = { values = { status = initial }, watchers = {} }
  local uiMock = setmetatable({}, { __index = function(_, name)
    return function(properties, children) return { kind = name, props = properties, children = children or {} } end
  end })
  local environment = setmetatable({
    ui = uiMock,
    math = setmetatable({ clamp = function(value, minimum, maximum) return math.min(maximum, math.max(minimum, value)) end }, { __index = math }),
    noctalia = {
      setUpdateInterval = function() end,
      pluginDir = function() return "/plugin" end,
      runAsync = function(args, callback)
        instance.copyArgs = args
        callback({ exitCode = instance.exitCode or 0 })
        return true
      end,
      nowMs = function() return 123 end,
      togglePanel = function() end,
      json = { encode = function() return "history" end },
      state = {
        get = function(key) return instance.values[key] end,
        set = function(key, value) instance.values[key] = value; if instance.watchers[key] then instance.watchers[key](value) end end,
        watch = function(key, callback) instance.watchers[key] = callback end,
      },
    },
    panel = { render = function(tree) instance.tree = tree end, setNeedsFrameTick = function() end, close = function() end },
  }, { __index = _G })
  local common = assert(loadfile(directory .. "common.luau", "t", environment))()
  instance.common = common
  environment.require = function(name) assert(name == "./common.luau"); return common end
  local handle = assert(io.open(directory .. "panel.luau"))
  local source = handle:read("a")
  handle:close()
  source = source:gsub("([%a_][%w_]*)%s*%+=%s*([^\r\n]+)", "%1 = %1 + %2")
  assert(load(source, "panel.luau", "t", environment))()
  environment.onOpen()
  function instance.find(key)
    local found = nil
    local function visit(node)
      if node.props.key == key or node.props.text == key then found = node end
      for _, child in ipairs(node.children) do visit(child) end
    end
    visit(instance.tree)
    return found
  end
  return instance
end

test("Copy targets the selected full reply only on click", function()
  local reply = "**Caption**\n\nCachyOS · " .. string.rep("abc", 900)
  local instance = runtime({ phase = "idle", conversation_id = "abc", conversation_message_count = 53, history = {
    { role = "user", content = "question" },
    { role = "assistant", content = reply },
    { role = "assistant", content = "another reply" },
  } })
  assert(not instance.find("copy-reply-1") and instance.copyArgs == nil)
  instance.find("copy-reply-2").props.onClick()
  assert(table.concat(instance.copyArgs, "|") == "/usr/bin/python3|/plugin/copy_reply.py|abc|53|2")
  assert(instance.find("Copied"))
  instance.exitCode = 1
  instance.find("copy-reply-3").props.onClick()
  assert(instance.copyArgs[5] == "3" and instance.find("Copy failed") and instance.values.command == nil)
end)

test("wake hints advertise only the exact Hey Jarvis phrase", function()
  local state = { phase = "idle", wake_enabled = true, wake_listening = true, history = {} }
  local instance = runtime(state)
  assert(instance.common.phaseLabel(state) == "SAY HEY JARVIS")
  assert(instance.common.summary(state) == "Say “Hey Jarvis” followed by your question.")
  assert(instance.find("Wake phrase is on: say Hey Jarvis, then your question. Wake detection stays on this computer."))
  assert(instance.find("wake-toggle").props.tooltip == "Turn off listening for Hey Jarvis")
  instance.watchers.status({ phase = "idle", wake_enabled = false, history = {} })
  assert(instance.find("wake-toggle").props.tooltip == "Listen locally for Hey Jarvis")
  assert(instance.values.command == nil)
end)

test("system approval reserves a bounded viewport and keeps full details", function()
  local detail = string.rep("Exact command detail line\n", 1800)
  local instance = runtime({ phase = "confirming", pending = { type = "system", label = "Review this command", detail = detail, approval_id = "nonce-123" }, history = {} })
  local viewport = assert(instance.find("approval-detail-viewport"))
  assert(viewport.kind == "column" and viewport.props.height == 180 and viewport.props.clip == true)
  assert(viewport.children[1].kind == "scroll" and viewport.children[1].props.flexGrow == 1)
  assert(viewport.children[1].children[1].props.text == detail)
  assert(instance.find("composer").props.visible == false)
  assert(instance.find("conversation-navigation").props.visible == false)
  assert(instance.values.command == nil)
  instance.find("Approve action").props.onClick()
  assert(instance.values.command.action == "approve" and instance.values.command.text == "nonce-123")
end)

test("ordinary confirmation hides irrelevant command viewport", function()
  local instance = runtime({ phase = "confirming", pending = { type = "launch", label = "Open browser", approval_id = "desktop-123" } })
  assert(instance.find("approval-detail-viewport").props.visible == false)
  assert(instance.find("Reject"))
  assert(instance.values.command == nil)
end)

test("composer and navigation return after confirmation ends", function()
  local instance = runtime({ phase = "confirming", pending = { type = "system", detail = "pwd", approval_id = "nonce-123" } })
  instance.watchers.status({ phase = "idle", history = {} })
  assert(instance.find("composer").props.visible == true)
  assert(instance.find("conversation-navigation").props.visible == true)
  assert(instance.find("approval") == nil)
  assert(instance.values.command == nil)
end)

test("message review exposes full exact content and approval nonce", function()
  local detail = "ACCOUNT: Personal Gmail\nTO: person@example.test\n" .. string.rep("Exact message line\n", 200)
  local instance = runtime({ phase = "confirming", pending = { type = "message", label = "Send one message", detail = detail, approval_id = "message-nonce" } })
  assert(instance.find("approval-detail-viewport").props.visible == true)
  assert(instance.find(detail).props.text == detail)
  instance.find("Approve and send").props.onClick()
  assert(instance.values.command.action == "approve")
  assert(instance.values.command.text == "message-nonce")
end)

io.write(string.format("Panel tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

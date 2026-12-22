local directory = arg[0]:match("^(.*[/\\])") or "./"
local passed = 0
local failed = 0

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then passed = passed + 1 else failed = failed + 1; io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n") end
end

local function account(identifier, provider, capability)
  return { id = identifier, provider = provider, label = identifier, address = "test@example.invalid", status = "connected", capabilities = { capability } }
end

local function runtime(initial)
  local instance = { values = { status = initial or { phase = "idle", messaging = {} } }, watchers = {}, commands = {}, opened = {}, encoded = {}, renders = 0 }
  local environment = setmetatable({
    ui = setmetatable({}, { __index = function(_, name)
      return function(properties, children) return { kind = name, props = properties, children = children or {} } end
    end }),
    noctalia = {
      nowMs = function() return 100 end,
      setUpdateInterval = function() end,
      togglePanel = function(identifier) table.insert(instance.opened, identifier) end,
      json = { encode = function(value)
        if instance.invalidJson then error("invalid JSON") end
        table.insert(instance.encoded, value)
        return "JSON-" .. tostring(#instance.encoded)
      end },
      state = {
        get = function(key) return instance.values[key] end,
        set = function(key, value)
          instance.values[key] = value
          if key == "command" then table.insert(instance.commands, value) end
        end,
        watch = function(key, callback) instance.watchers[key] = callback end,
      },
    },
    panel = { render = function(tree) instance.tree = tree; instance.renders = instance.renders + 1 end, close = function() instance.closed = true end },
  }, { __index = _G })
  local common = assert(loadfile(directory .. "common.luau", "t", environment))()
  environment.require = function(name) assert(name == "./common.luau"); return common end
  local handle = assert(io.open(directory .. "messaging.luau"))
  local source = handle:read("a")
  handle:close()
  source = source:gsub("([%a_][%w_]*)%s*%+=%s*([^\r\n]+)", "%1 = %1 + %2")
  assert(load(source, "messaging.luau", "t", environment))()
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
  function instance.publish(value)
    instance.values.status = value
    instance.watchers.status(value)
  end
  function instance.choose(index)
    instance.find("messaging-account-choice").props.onChange(index)
  end
  function instance.edit(key, value)
    local node = instance.find(key)
    assert(node, "missing field " .. key)
    node.props.onChange(value)
  end
  environment.onOpen()
  return instance
end

test("open, update and status rendering perform no account or inbox operations", function()
  local instance = runtime()
  assert(instance.find("Connect an account") and instance.find("messaging-refresh"))
  assert(instance.find("messaging-review").props.enabled == false)
  instance.environment.update()
  instance.publish({ phase = "idle", messaging = {} })
  assert(#instance.commands == 0 and #instance.opened == 0)
  assert(instance.find("No accounts are set up yet. Add an account above, finish setup, then choose Refresh."))
end)

test("connect buttons send only fixed provider identifiers after clicks", function()
  local instance = runtime()
  for index, provider in ipairs({ "gmail", "outlook", "teams", "beeper" }) do
    instance.find("connect-" .. provider).props.onClick()
    assert(instance.commands[index].action == "messaging-connect")
    assert(instance.commands[index].text == provider)
  end
  assert(#instance.encoded == 0)
end)

test("refresh and choosing an account never load chats implicitly", function()
  local instance = runtime({ phase = "idle", messaging = { accounts = { account("chat-one", "beeper", "chat") } } })
  instance.choose(1)
  assert(#instance.commands == 0)
  instance.find("messaging-refresh").props.onClick()
  assert(#instance.commands == 1 and instance.commands[1].action == "messaging-refresh")
end)

test("email review preserves exact content and only hands off to Chat", function()
  local instance = runtime({ phase = "idle", messaging = { accounts = { account("mail-one", "gmail", "email") } } })
  instance.choose(1)
  instance.edit("recipient-1", "  recipient@example.invalid  ")
  instance.edit("subject-1", " literal subject ")
  local text = "Hi\n2**3 and C:\\weather\\32F.txt\n<script>literal</script>"
  instance.edit("message-body-1", text)
  assert(instance.find("messaging-review").props.enabled == true)
  instance.find("messaging-review").props.onClick()
  assert(#instance.commands == 1 and instance.commands[1].action == "messaging-prepare")
  local payload = instance.encoded[1]
  assert(payload.account_id == "mail-one" and payload.recipient == "recipient@example.invalid")
  assert(payload.subject == " literal subject " and payload.text == text and payload.chat_id == nil)
  assert(instance.opened[1] == "eugene/jarvis:chat")
end)

test("chat query is explicit and canonical loaded chat is required for review", function()
  local initial = { phase = "idle", messaging = { accounts = { account("chat-one", "teams", "chat") } } }
  local instance = runtime(initial)
  instance.choose(1)
  instance.edit("chat-query-1", "  Work team  ")
  instance.edit("message-body-1", "Hello team")
  assert(instance.find("messaging-review").props.enabled == false)
  instance.find("load-chats").props.onClick()
  assert(instance.commands[1].action == "messaging-chats")
  assert(instance.encoded[1].account_id == "chat-one" and instance.encoded[1].query == "Work team")
  initial.messaging.chat_account_id = "chat-one"
  initial.messaging.chats = { { id = "canonical-opaque-id", title = "Work team", detail = "Existing group" } }
  instance.publish(initial)
  instance.find("chat-choice-1").props.onChange(1)
  assert(instance.find("messaging-review").props.enabled == true)
  instance.find("messaging-review").props.onClick()
  assert(instance.commands[2].action == "messaging-prepare")
  assert(instance.encoded[2].chat_id == "canonical-opaque-id" and instance.encoded[2].recipient == nil)
end)

test("chat results from another account cannot become a destination", function()
  local initial = { phase = "idle", messaging = { accounts = { account("chat-one", "beeper", "chat") }, chat_account_id = "different-account", chats = { { id = "wrong", title = "Wrong account" } } } }
  local instance = runtime(initial)
  instance.choose(1)
  instance.edit("message-body-1", "Hello")
  local choice = instance.find("chat-choice-1")
  assert(#choice.props.options == 1 and choice.props.enabled == false)
  choice.props.onChange(1)
  instance.find("messaging-review").props.onClick()
  assert(#instance.commands == 0)
end)

test("local drafts survive status refresh and remain separate per account", function()
  local initial = { phase = "idle", messaging = { accounts = { account("mail-one", "gmail", "email"), account("mail-two", "outlook", "email") } } }
  local instance = runtime(initial)
  instance.choose(1)
  instance.edit("message-body-1", "First account draft")
  instance.edit("recipient-1", "one@example.invalid")
  instance.publish(initial)
  assert(instance.find("message-body-1").props.value == "First account draft")
  instance.choose(2)
  assert(instance.find("message-body-2").props.value == "")
  instance.edit("message-body-2", "Second account draft")
  instance.choose(1)
  assert(instance.find("message-body-3").props.value == "First account draft")
  assert(instance.find("recipient-3").props.value == "one@example.invalid")
  assert(#instance.commands == 0)
end)

test("busy state blocks stale callbacks as well as disabled controls", function()
  for _, blocking in ipairs({ { phase = "working" }, { phase = "confirming" }, { phase = "idle", pending = {} }, { phase = "idle", messagingBusy = true } }) do
    local initial = { phase = "idle", messaging = { accounts = { account("mail-one", "gmail", "email") } } }
    local instance = runtime(initial)
    instance.choose(1)
    instance.edit("recipient-1", "one@example.invalid")
    instance.edit("message-body-1", "Message")
    local click = instance.find("messaging-review").props.onClick
    initial.phase = blocking.phase
    initial.pending = blocking.pending
    initial.messaging.busy = blocking.messagingBusy
    instance.publish(initial)
    assert(instance.find("messaging-review").props.enabled == false)
    click()
    instance.find("messaging-expand-setup").props.onClick()
    instance.find("connect-gmail").props.onClick()
    instance.find("messaging-refresh").props.onClick()
    assert(#instance.commands == 0)
  end
end)

test("selected account collapses setup without initiating a connection", function()
  local instance = runtime({ phase = "idle", messaging = { accounts = { account("mail-one", "gmail", "email") } } })
  instance.choose(1)
  assert(instance.find("messaging-setup") == nil and instance.find("messaging-setup-collapsed"))
  instance.find("messaging-expand-setup").props.onClick()
  assert(instance.find("connect-gmail"))
  instance.find("messaging-collapse-setup").props.onClick()
  assert(instance.find("messaging-setup-collapsed"))
  assert(#instance.commands == 0)
end)

test("disconnected and unsupported accounts cannot prepare messages", function()
  local disconnected = account("mail-one", "gmail", "email")
  disconnected.status = "not_setup"
  local instance = runtime({ phase = "idle", messaging = { accounts = { disconnected, account("unknown", "unknown", "send-anything") } } })
  instance.choose(1)
  instance.edit("recipient-1", "one@example.invalid")
  instance.edit("message-body-1", "Message")
  instance.find("messaging-review").props.onClick()
  assert(#instance.commands == 0)
  instance.choose(2)
  assert(instance.find("unsupported-capability") and instance.find("messaging-review").props.enabled == false)
end)

test("removed accounts and malformed duplicate rows fail closed", function()
  local initial = { phase = "idle", messaging = { accounts = { false, {}, account("mail-one", "gmail", "email"), account("mail-one", "gmail", "email") } } }
  local instance = runtime(initial)
  assert(#instance.find("messaging-account-choice").props.options == 2)
  instance.choose(1)
  instance.edit("recipient-1", "one@example.invalid")
  instance.edit("message-body-1", "Message")
  initial.messaging.accounts = {}
  instance.publish(initial)
  assert(instance.find("messaging-compose") == nil)
  instance.find("messaging-review").props.onClick()
  assert(#instance.commands == 0)
end)

test("full backend notices and errors remain readable in the scrolling content", function()
  local detail = string.rep("Detailed setup guidance. ", 100)
  local instance = runtime({ phase = "idle", messaging = { error = detail, notice = "Terminal setup is still in progress." } })
  assert(instance.find("messaging-error").props.text == detail)
  assert(instance.find("messaging-error").props.maxLines == nil)
  assert(instance.find("messaging-notice").props.text == "Terminal setup is still in progress.")
  assert(instance.find("messaging-content").kind == "scroll")
end)

test("JSON encoding failure never issues an action or opens approval", function()
  local instance = runtime({ phase = "idle", messaging = { accounts = { account("mail-one", "gmail", "email") } } })
  instance.choose(1)
  instance.edit("recipient-1", "one@example.invalid")
  instance.edit("message-body-1", "Message")
  instance.invalidJson = true
  instance.find("messaging-review").props.onClick()
  assert(instance.find("messaging-local-error"))
  assert(#instance.commands == 0 and #instance.opened == 0)
end)

test("closing hides status rerenders and does not discard the local draft", function()
  local initial = { phase = "idle", messaging = { accounts = { account("mail-one", "gmail", "email") } } }
  local instance = runtime(initial)
  instance.choose(1)
  instance.edit("message-body-1", "Unsent draft")
  instance.environment.onClose()
  local renders = instance.renders
  instance.publish(initial)
  assert(instance.renders == renders and #instance.commands == 0)
  instance.environment.onOpen()
  assert(instance.find("message-body-1").props.value == "Unsent draft")
end)

io.write(string.format("Messaging UI tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

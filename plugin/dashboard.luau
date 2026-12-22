local Jarvis = require("./common.luau")
local Dashboard = {}
local mono = "DejaVu Sans Mono"
local colors = {
  panel = "#06131b60",
  line = "#489b9b85",
  faint = "#244b5155",
  teal = "#6be4dd",
  secondary = "#a8cfeb",
  text = "#edf8f8",
  muted = "#aec5cb",
  amber = "#d5ad68",
  red = "#ec8e95",
}

local function text(value, size, color, width, lines)
  return ui.label({ text = tostring(value), fontSize = size or 12, color = color or colors.text, maxWidth = width, maxLines = lines, shadow = true })
end

local function micro(value, color, width)
  return ui.label({ text = tostring(value), fontSize = 10, fontFamily = mono, color = color or colors.muted, maxWidth = width, maxLines = 1, shadow = true })
end

local function separator()
  return ui.separator({ thickness = 1, spacing = 0, color = colors.line })
end

local function heading(title, detail)
  return ui.row({ gap = 8, align = "center" }, {
    ui.label({ text = title, fontSize = 11, fontFamily = mono, fontWeight = "bold", color = colors.text, flexGrow = 1, shadow = true }),
    micro(detail or "", colors.teal),
  })
end

local function frame(key, height, children, width, gap)
  return ui.column({ key = key, gap = gap or 6, padding = 10, width = width, height = height, fill = colors.panel, border = colors.line, borderWidth = 1, radius = 0, clip = true }, children)
end

local function button(title, glyph, callback, primary, enabled, tooltip)
  local allowed = enabled ~= false
  local foreground = primary and "#051617" or colors.teal
  local children = {}
  if glyph then table.insert(children, ui.glyph({ name = glyph, size = 12, color = foreground })) end
  table.insert(children, ui.label({ text = title, fontSize = 10, fontFamily = mono, color = foreground }))
  return ui.row({ gap = 5, height = 26, paddingH = 8, align = "center", justify = "center", fill = primary and colors.teal or "#061b2260", border = primary and "#86eeea" or "#5aa4ac90", borderWidth = 1, radius = 0, opacity = allowed and 1 or 0.4, tooltip = tooltip, onClick = function() if allowed then callback() end end }, children)
end

local function number(value)
  if type(value) ~= "number" then return "—" end
  if value >= 1000000 then return string.format("%.2fM", value / 1000000) end
  if value >= 10000 then return string.format("%.1fk", value / 1000) end
  return tostring(math.floor(value))
end

local function unwrap(value)
  if type(value) == "table" then return value.data end
  return value
end

local function metric(title, value)
  return ui.column({ gap = 4, flexGrow = 1 }, {
    micro(title),
    ui.label({ text = value, fontSize = 18, fontFamily = mono, color = colors.text, shadow = true }),
  })
end

function Dashboard.create(kind)
  local state = noctalia.state.get("status") or Jarvis.initial
  local layout = noctalia.state.get("dashboard-layout") or { width = 620, height = 764, centerWidth = 2037, fullWidth = 3317, headerHeight = 52, greetingHeight = 72, controlsHeight = 180, totalHeight = 832 }
  local monitor = nil
  local monitorState = noctalia.state.get("monitor") or {}
  local notifications = {}
  local notificationsReady = false
  local notificationError = false
  local notificationBusy = false
  local dnd = nil
  local lastDnd = 0
  local previews = noctalia.getConfig("notification_previews") ~= false
  local selectedMetric = "cpu"
  local desktop = nil
  local desktopState = {}
  local captureDesktop = nil
  local captureState = {}
  local view = {}

  local function graph(values, width, height, second)
    if type(values) ~= "table" or #values < 2 then
      return ui.column({ height = height, justify = "center", gap = 6 }, {
        micro("WAITING FOR LIVE SAMPLES", colors.muted, width),
        ui.separator({ thickness = 1, spacing = 0, color = colors.faint }),
      })
    end
    return ui.graph({ values = values, values2 = second, width = width, height = height, color = colors.teal, color2 = colors.secondary, lineWidth = 1.2, fillOpacity = 0.04 })
  end

  local function monitorCard(height)
    local width = layout.width - 24
    local detailed = height >= 300
    local rows = {}
    local labels = { { "cpu", "CPU", "cpu" }, { "ram", "RAM", "device-desktop" }, { "gpu", "GPU", "device-gamepad" }, { "storage", "STORAGE", "database" }, { "network", "NETWORK", "network" } }
    for _, item in ipairs(labels) do
      local identifier = item[1]
      local reading = type(monitorState[identifier]) == "table" and monitorState[identifier] or {}
      local available = reading.primary and reading.primary ~= "Unavailable" and reading.primary ~= "—"
      local children = {
        ui.row({ gap = 7, height = 18, align = "center" }, {
          ui.glyph({ name = item[3], size = 13, color = selectedMetric == identifier and colors.teal or colors.muted }),
          ui.label({ text = item[2], width = layout.width < 300 and 55 or 72, fontSize = 10, fontFamily = mono, color = colors.muted, shadow = true }),
          ui.label({ text = reading.primary or "—", flexGrow = 1, fontSize = layout.width < 300 and 10 or 14, fontFamily = mono, maxWidth = width - 94, maxLines = 1, color = available and colors.text or colors.muted, shadow = true }),
        }),
      }
      if detailed then table.insert(children, micro(reading.detail or "Waiting for a local sample", colors.muted, width - 8)) end
      if type(reading.percent) == "number" then
        table.insert(children, ui.progress({ progress = math.clamp(reading.percent / 100, 0, 1), height = 2, fill = colors.teal, track = colors.faint, radius = 0 }))
      else
        table.insert(children, ui.spacer({ height = 2 }))
      end
      table.insert(rows, ui.column({ key = "monitor-" .. identifier, gap = 2, paddingH = 4, fill = selectedMetric == identifier and "#317f8620" or "#00000000", onClick = function() selectedMetric = identifier; view.render() end, tooltip = reading.detail or "Show " .. item[2] .. " history" }, children))
    end
    local selected = type(monitorState[selectedMetric]) == "table" and monitorState[selectedMetric] or {}
    local values = selectedMetric == "network" and selected.rxHistory or selected.history
    local second = selectedMetric == "network" and selected.txHistory or nil
    local caption = selectedMetric == "network" and "RX / TEAL · TX / BLUE · AUTO-SCALED" or string.upper(selectedMetric) .. " UTILIZATION / OBSERVED SAMPLES"
    local children = {
      heading("SYSTEM MONITOR", layout.width < 300 and "" or "LOCAL / LIVE"),
      separator(),
      ui.column({ gap = height < 220 and 2 or 4 }, rows),
    }
    if height >= 220 then
      table.insert(children, graph(values, width, math.max(18, height - (detailed and 278 or 212)), second))
      table.insert(children, micro(caption, colors.muted, width))
    end
    return frame("system-monitor", height, children, nil, height < 220 and 4 or 6)
  end

  local function notificationCard(height)
    local rows = {}
    local width = layout.width - 24
    if notificationError then
      table.insert(rows, text("Live alerts unavailable. Open notification center for history.", 12, colors.muted, width, 3))
    elseif not notificationsReady then
      table.insert(rows, text("Connecting to Noctalia notifications…", 12, colors.muted, width, 2))
    elseif #notifications == 0 then
      local empty = { micro("NO ACTIVE ALERTS", colors.teal, width) }
      if height >= 120 then table.insert(empty, text("Open notification center for history.", 10, colors.muted, width, 1)) end
      table.insert(rows, ui.column({ gap = 3 }, empty))
    else
      local compact = height < 170
      local limit = math.max(0, math.min(4, math.floor((height - 74) / (compact and 26 or (previews and 62 or 43)))))
      for index = #notifications, math.max(1, #notifications - limit + 1), -1 do
        local notification = notifications[index]
        local app = tostring(unwrap(notification.app_name) or "Application")
        local summary = tostring(unwrap(notification.summary) or "Notification")
        local body = tostring(unwrap(notification.body) or "")
        local urgency = tonumber(unwrap(notification.urgency)) or 1
        local children = { micro(app, urgency == 2 and colors.red or colors.teal, width - 14) }
        if previews then
          table.insert(children, text(summary, 12, colors.text, width - 14, 1))
          if body ~= "" and not compact then table.insert(children, text(body, 11, colors.muted, width - 14, 1)) end
        else
          table.insert(children, text("Preview hidden", 11, colors.muted))
        end
        if height < 120 then children = { micro(previews and summary or app .. " / preview hidden", colors.text, width - 14) } end
        table.insert(rows, ui.column({ key = "notification-" .. tostring(unwrap(notification.id) or index), gap = 2, padding = compact and 0 or 6, border = colors.faint, fill = "#09181d40", radius = 0 }, children))
      end
    end
    return frame("notifications", height, {
      heading(layout.width < 300 and "NOTIFICATIONS" or "LIVE NOTIFICATIONS", notificationError and "—" or (notificationsReady and tostring(#notifications) or "")),
      separator(),
      ui.column({ key = "live-notifications", flexGrow = 1, gap = 5, clip = true }, rows),
      ui.row({ gap = 6, align = "center" }, {
        button("HISTORY", "external-link", function()
          noctalia.runAsync({ "noctalia", "msg", "panel-open", "control-center", "notifications" }, function() end)
        end),
        ui.spacer({ flexGrow = 1 }),
        micro(dnd == nil and "DND —" or (dnd and "DND ON" or "DND OFF")),
      }),
    })
  end

  local function desktopAction(name)
    if captureDesktop and (name:match("^screenshot%-") or name:match("^record%-") or name:match("^recording%-")) then
      captureDesktop.action(name)
    elseif desktop then desktop.action(name) end
  end

  local function weatherCard(height, cardWidth)
    cardWidth = cardWidth or layout.width
    local weather = type(desktopState.weather) == "table" and desktopState.weather or {}
    local width = cardWidth - 24
    local compact = height < 180
    local children = { heading("WEATHER", weather.available and "LIVE" or "—") }
    if height >= 130 then table.insert(children, separator()) end
    table.insert(children,
      ui.row({ gap = 10, height = compact and 34 or 48, align = "center" }, {
        ui.glyph({ name = weather.icon or "cloud", size = compact and 23 or 36, color = colors.teal }),
        ui.label({ text = tostring(weather.temperature or "—"), fontSize = compact and 26 or 36, fontFamily = mono, maxWidth = cardWidth < 300 and 90 or 100, maxLines = 1, color = colors.text, shadow = true }),
        ui.column({ flexGrow = 1, gap = 4, visible = cardWidth >= 300 }, {
          text(weather.condition or "Weather unavailable", 11, colors.text, math.max(1, width - 140), 1),
          micro(weather.location or "Configure location", colors.teal, math.max(1, width - 140)),
        }),
      })
    )
    if height >= 155 then table.insert(children, micro(weather.detail or "Uses configured local weather", colors.muted, width)) end
    if cardWidth < 300 and height >= 155 then table.insert(children, micro(weather.condition or "Configure location", colors.muted, width)) end
    table.insert(children, ui.spacer({ flexGrow = 1 }))
    local controls = { button("WEATHER", "map-pin", function() desktopAction("weather-settings") end) }
    if cardWidth >= 300 then table.insert(controls, button("REFRESH", "refresh", function() desktopAction("weather-refresh") end)) end
    table.insert(children, ui.row({ gap = 6, align = "center" }, controls))
    return frame("weather", height, children, cardWidth)
  end

  local function connectionsCard(height, cardWidth)
    cardWidth = cardWidth or layout.width
    local connections = type(desktopState.connections) == "table" and desktopState.connections or {}
    local width = cardWidth - 24
    local rows = {}
    local items = { { "wifi", "WI-FI", "wifi" }, { "ethernet", "ETHERNET", "ethernet" }, { "bluetooth", "BLUETOOTH", "bluetooth" } }
    for _, item in ipairs(items) do
      local connection = type(connections[item[1]]) == "table" and connections[item[1]] or {}
      local details = connection.name
      if connection.detail and connection.detail ~= "" then details = details and details ~= "" and details .. " · " .. connection.detail or connection.detail end
      local cells = {
        ui.row({ gap = 6, align = "center" }, {
          ui.glyph({ name = item[3], size = 13, color = colors.teal }),
          ui.label({ text = item[2], fontSize = cardWidth < 300 and 9 or 10, fontFamily = mono, color = colors.text, flexGrow = 1, shadow = true }),
          micro(connection.status or "—", colors.muted, math.max(42, width * 0.48)),
        }),
      }
      if height >= 205 then table.insert(cells, text(details or "Waiting for local status", 10, colors.muted, width, 1)) end
      table.insert(rows, ui.column({ key = "connection-" .. item[1], gap = 3, onClick = function() desktopAction(item[1] == "bluetooth" and "bluetooth-settings" or "connections-settings") end, tooltip = details or "Manage connection" }, cells))
    end
    local children = { heading("CONNECTIONS", cardWidth >= 260 and "LOCAL" or "") }
    if height >= 140 then table.insert(children, separator()) end
    table.insert(children, ui.column({ gap = height < 205 and 5 or 9 }, rows))
    table.insert(children, ui.spacer({ flexGrow = 1 }))
    if height >= 140 then table.insert(children, button("CONNECTIONS", "adjustments", function() desktopAction("connections-settings") end)) end
    return frame("connections", height, children, cardWidth)
  end

  local function captureCard(height, cardWidth)
    cardWidth = cardWidth or layout.width
    local capture = type(captureState.capture) == "table" and captureState.capture or {}
    local width = cardWidth - 24
    local screenshotButtons = {
      button("REGION", cardWidth >= 300 and "screenshot" or nil, function() desktopAction("screenshot-region") end),
      button("SCREEN", cardWidth >= 300 and "device-desktop" or nil, function() desktopAction("screenshot-fullscreen") end),
    }
    local recordingButtons = {
      button("RECORD", cardWidth >= 300 and "video" or nil, function() desktopAction("record-region") end, false, capture.recording ~= true),
      button("STOP", cardWidth >= 300 and "player-stop" or nil, function() desktopAction("recording-stop") end, capture.recording == true, capture.recording ~= false),
    }
    local children = {
      heading("SCREEN CAPTURE", capture.recording == true and "RECORDING" or ""),
      ui.row({ gap = 4, align = "center" }, screenshotButtons),
    }
    table.insert(children, ui.row({ gap = 4, align = "center" }, recordingButtons))
    local notice = type(captureState.notice) == "string" and captureState.notice ~= "" and captureState.notice or capture.detail
    if height >= 120 then table.insert(children, text(notice or "Capture starts only when you click.", 10, colors.muted, width, 1)) end
    return frame("screen-capture", height, children, cardWidth)
  end

  local function clipboardCard(width, height)
    local clipboard = type(desktopState.clipboard) == "table" and desktopState.clipboard or {}
    local revealed = clipboard.revealed == true
    local label = clipboard.kind or "LOCAL ONLY"
    local preview = revealed and clipboard.text or (clipboard.detail or "Clipboard content stays hidden until you choose Reveal.")
    local children = {
      heading("CLIPBOARD", string.upper(tostring(label))),
      text(preview or "No text is currently available.", 11, colors.muted, width - 28, height >= 120 and 2 or 1),
      ui.spacer({ flexGrow = 1 }),
      ui.row({ gap = 6, align = "center" }, {
        button(revealed and "HIDE" or "REVEAL", width >= 300 and (revealed and "eye-off" or "eye") or nil, function() desktopAction(revealed and "clipboard-hide" or "clipboard-reveal") end),
        button("HISTORY", width >= 300 and "clipboard" or nil, function() desktopAction("clipboard-history") end),
      }),
    }
    if height >= 120 then table.insert(children, micro("NOT SENT TO AI / NOT STORED BY JARVIS", colors.muted, width - 24)) end
    return frame("clipboard", height, children, width, 4)
  end

  local function usageValues()
    local usage = type(state.usage) == "table" and state.usage or {}
    local today = type(usage.today) == "table" and usage.today or {}
    local cost = type(today.cost_usd) == "number" and string.format("$%.4f", today.cost_usd) or "—"
    return today, cost
  end

  local function usageCard(width, height, compact)
    local today, cost = usageValues()
    if width < 300 then
      return frame("ai-usage", height, {
        heading("AI USAGE", "TODAY"),
        micro(number(today.requests) .. " REQUESTS / " .. number(today.total_tokens) .. " TOKENS", colors.text, width - 24),
        micro(cost .. " REPORTED USD", colors.teal, width - 24),
        micro("WIDGET ONLY / NO QUOTA", colors.muted, width - 24),
      }, width, 4)
    end
    local children = { heading("JARVIS AI USAGE", "TODAY"), separator() }
    if compact then
      table.insert(children, ui.row({ gap = 10 }, {
        metric("REQUESTS", number(today.requests)),
        metric("TOKENS", number(today.total_tokens)),
        metric("REPORTED USD", cost),
      }))
    else
      table.insert(children, ui.row({ gap = 12, align = "center" }, {
        ui.label({ text = number(today.requests), fontSize = 30, fontFamily = mono, color = colors.text, shadow = true }),
        micro("REQUESTS / " .. number(today.successful) .. " COMPLETE / " .. number(today.failed) .. " FAILED", colors.teal, width - 94),
      }))
      table.insert(children, ui.row({ gap = 10 }, {
        metric("INPUT TOKENS", number(today.input_tokens)),
        metric("OUTPUT TOKENS", number(today.output_tokens)),
        metric("REPORTED USD", cost),
      }))
    end
    table.insert(children, micro("WIDGET ONLY / ACCOUNT QUOTA UNAVAILABLE", colors.muted, width - 24))
    return frame("ai-usage", height, children, width)
  end

  local function controlsRows(width)
    local narrow = width < 240
    local first = {}
    if state.phase == "confirming" then
      table.insert(first, button(narrow and "REVIEW" or "REVIEW ACTION", not narrow and "shield-check" or nil, Jarvis.openChat, true))
      table.insert(first, button("REJECT", not narrow and "x" or nil, function() Jarvis.send("reject") end))
    else
      local title = state.phase == "listening" and "FINISH" or (Jarvis.active(state) and "CANCEL" or "TALK")
      table.insert(first, button(title, not narrow and Jarvis.listenGlyph(state) or nil, function() Jarvis.listen(state) end, true))
    end
    local second = {
      button(state.wake_enabled and "WAKE ON" or "WAKE OFF", not narrow and "ear" or nil, function() Jarvis.send("toggle-wake") end),
      button(state.voice_enabled == false and "MUTED" or "VOICE ON", not narrow and (state.voice_enabled == false and "volume-off" or "volume") or nil, function() Jarvis.send("toggle-voice") end),
    }
    return first, second
  end

  local function voiceCard(width, height)
    local first, second = controlsRows(width)
    local status = state.wake_enabled and (state.wake_listening and "Listening locally for Hey Jarvis" or "Hey Jarvis enabled / standby") or "Wake phrase off / click Talk to record"
    if state.phase == "idle" and state.radio_playing then status = "Radio playing · use Talk or stop radio" end
    if state.phase == "confirming" then status = "Review the full action before approving. Nothing runs yet." end
    local children = {
      heading(width < 240 and "VOICE" or "VOICE CONTROLS", width >= 400 and "LOCAL AUDIO" or ""),
      micro(Jarvis.phaseLabel(state), state.phase == "confirming" and colors.amber or colors.teal, width - 24),
      ui.row({ gap = 5, align = "center" }, first),
      ui.row({ gap = 5, align = "center" }, second),
    }
    if height >= 140 then table.insert(children, text(status, 10, colors.muted, width - 24, 1)) end
    return frame("voice-controls", height, children, width, 4)
  end

  local function renderControls()
    layer.render(ui.column({ key = "sidebar-utilities", width = layout.width, height = layout.controlsHeight, gap = 6 }, {
      usageCard(layout.width, layout.usageHeight or 125, true),
      clipboardCard(layout.width, layout.clipboardHeight or 125),
    }))
  end

  local function compactTools()
    local weather = desktopState.weather or {}
    local connections = desktopState.connections or {}
    local capture = captureState.capture or {}
    local connectionButtons = {}
    for _, item in ipairs({ { "wifi", "WI-FI" }, { "ethernet", "ETH" }, { "bluetooth", "BT" } }) do
      local connection = connections[item[1]] or {}
      table.insert(connectionButtons, button(item[2], nil, function() desktopAction(item[1] == "bluetooth" and "bluetooth-settings" or "connections-settings") end, false, true, (connection.status or "Unavailable") .. " · " .. (connection.name or "")))
    end
    local voiceButtons = {}
    if state.phase == "confirming" then
      voiceButtons = { button("REVIEW", nil, Jarvis.openChat, true), button("REJECT", nil, function() Jarvis.send("reject") end) }
    else
      voiceButtons = {
        button(state.phase == "listening" and "DONE" or (Jarvis.active(state) and "CANCEL" or "TALK"), nil, function() Jarvis.listen(state) end, true),
        button("WAKE", nil, function() Jarvis.send("toggle-wake") end, state.wake_enabled == true, true, state.wake_enabled and "Hey Jarvis listening on" or "Hey Jarvis listening off"),
        button("VOICE", nil, function() Jarvis.send("toggle-voice") end, state.voice_enabled ~= false, true, state.voice_enabled == false and "Voice muted" or "Voice on"),
      }
    end
    return frame("compact-desktop-tools", layout.rightToolsHeight, {
      heading("DESKTOP TOOLS", ""),
      ui.row({ gap = 5, align = "center" }, { micro(weather.temperature or "—", colors.teal, 70), ui.spacer({ flexGrow = 1 }), button("WEATHER", nil, function() desktopAction("weather-settings") end, false, true, weather.condition or "Configure weather") }),
      ui.row({ gap = 4, align = "center" }, connectionButtons),
      ui.row({ gap = 4, align = "center" }, { button("REGION", nil, function() desktopAction("screenshot-region") end), button("SCREEN", nil, function() desktopAction("screenshot-fullscreen") end) }),
      ui.row({ gap = 4, align = "center" }, { button("RECORD", nil, function() desktopAction("record-region") end, false, capture.recording ~= true), button("STOP", nil, function() desktopAction("recording-stop") end, capture.recording == true, capture.recording ~= false) }),
      ui.row({ gap = 4, align = "center" }, voiceButtons),
    }, layout.width, 4)
  end

  function view.render()
    if kind == "history" then
      layer.render(ui.column({ key = "left-system-monitor", width = layout.width, height = layout.historyHeight, gap = 6 }, {
        monitorCard(layout.monitorHeight or 280),
        notificationCard(layout.notificationHeight or 125),
      }))
    elseif kind == "status" then
      if layout.width < 300 then layer.render(compactTools()); return end
      local halfWidth = (layout.width - 6) / 2
      local height = layout.toolsRowHeight or 145
      layer.render(ui.column({ key = "desktop-tools", width = layout.width, height = layout.rightToolsHeight, gap = 6, clip = true }, {
        ui.row({ gap = 6 }, { weatherCard(height, halfWidth), connectionsCard(height, halfWidth) }),
        ui.row({ gap = 6 }, { captureCard(height, halfWidth), voiceCard(halfWidth, height) }),
      }))
    elseif kind == "header" then
      local children = {
        ui.column({ gap = 2, width = 165 }, {
          ui.label({ text = "JARVIS", fontSize = 16, fontFamily = mono, fontWeight = "bold", color = colors.text, shadow = true }),
          micro("DESKTOP COMMAND CENTER", colors.muted),
        }),
        micro("OVERVIEW", colors.teal),
        micro("SYSTEM MONITOR", colors.muted),
        button("SETTINGS", nil, Jarvis.openSettings),
        ui.spacer({ flexGrow = 1 }),
      }
      if layout.fullWidth >= 1100 then table.insert(children, micro("LIVE LOCAL TELEMETRY / LOCAL AUDIO", colors.muted)) end
      table.insert(children, ui.column({ gap = 3, align = "end" }, {
        ui.label({ text = noctalia.formatTime("%H:%M:%S"), fontSize = 17, fontFamily = mono, color = colors.text, shadow = true }),
        micro(noctalia.formatTime("%a %d %b %Y")),
      }))
      layer.render(ui.row({ key = "command-header", width = layout.fullWidth, height = layout.headerHeight or 52, gap = layout.fullWidth < 1100 and 10 or 22, paddingH = 12, align = "center", fill = "#06131b50", border = colors.line, radius = 0 }, children))
    elseif kind == "greeting" then
      local hour = tonumber(noctalia.formatTime("%H")) or 12
      local greeting = hour < 12 and "Good morning" or (hour < 18 and "Good afternoon" or "Good evening")
      local name = state.preferred_name or ""
      greeting = greeting .. (name ~= "" and ", " .. name .. "." or ".")
      local message = state.phase == "idle" and (state.wake_enabled and "Say Hey Jarvis when you need me." or "Your desktop assistant is standing by.") or Jarvis.phaseLabel(state)
      if state.phase == "idle" and state.radio_playing then message = "Radio playing · use Talk or stop radio" end
      layer.render(ui.column({ key = "center-greeting", width = layout.centerWidth, height = layout.greetingHeight or 72, gap = 8, align = "center", justify = "center" }, {
        ui.label({ key = "personalized-greeting", text = greeting, fontSize = layout.compact and 23 or 28, maxWidth = layout.centerWidth - 24, maxLines = 1, textAlign = "center", fontWeight = "bold", color = colors.text, shadow = true }),
        ui.label({ text = message, fontSize = 12, maxWidth = layout.centerWidth - 24, maxLines = 1, color = colors.muted, textAlign = "center", shadow = true }),
      }))
    elseif kind == "backdrop" then
      layer.render(ui.box({ key = "transparent-backdrop", width = layout.backdropWidth or layout.fullWidth + 24, height = layout.backdropHeight or (layout.totalHeight or layout.height + 68) + 24, fill = "#00000000" }))
    else
      renderControls()
    end
  end

  local function pollNotifications()
    if notificationBusy then return end
    notificationBusy = true
    local queued = noctalia.runAsync({ "busctl", "--user", "--json=short", "call", "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "GetNotifications" }, function(result)
      notificationBusy = false
      local decoded = noctalia.json.decode(result.stdout or "")
      if result.exitCode == 0 and type(decoded) == "table" and type(decoded.data) == "table" and type(decoded.data[1]) == "table" then
        notifications = decoded.data[1]
        notificationsReady = true
        notificationError = false
      else
        notifications = {}
        notificationError = true
      end
      view.render()
    end)
    if not queued then notificationBusy = false end
    if noctalia.nowMs() - lastDnd > 15000 then
      lastDnd = noctalia.nowMs()
      noctalia.runAsync({ "noctalia", "msg", "notification-dnd-status" }, function(result)
        if result.exitCode == 0 then dnd = (result.stdout or ""):match("^%s*on") ~= nil end
        view.render()
      end)
    end
  end

  function view.update()
    if monitor then
      monitorState = monitor.update()
      noctalia.state.set("monitor", monitorState)
    end
    if kind == "history" then pollNotifications() end
    if desktop then desktop.update() end
    if captureDesktop then captureDesktop.update() end
    view.render()
  end

  function view.onFrameTick(deltaMs)
  end

  function view.close()
    if monitor then monitor.close() end
    if desktop then desktop.close() end
    if captureDesktop then captureDesktop.close() end
  end

  noctalia.state.watch("status", function(value)
    if type(value) == "table" then state = value; view.render() end
  end)
  noctalia.state.watch("dashboard-layout", function(value)
    if type(value) == "table" then layout = value; view.render() end
  end)
  noctalia.state.watch("monitor", function(value)
    if type(value) == "table" then monitorState = value; if kind == "history" or kind == "status" then view.render() end end
  end)
  if kind == "history" then
    monitor = require("./monitor.luau").create()
    monitor.setVisible(noctalia.state.get("dashboard-visible") == true)
  end
  if kind == "status" or kind == "controls" then
    local loaded, DesktopData = pcall(require, "./desktop_data.luau")
    if loaded then
      desktop = DesktopData.create({ section = kind, onChange = function(value)
        if type(value) == "table" then desktopState = value; view.render() end
      end })
      desktop.setVisible(noctalia.state.get("dashboard-visible") == true)
      if kind == "status" then
        captureDesktop = DesktopData.create({ section = "capture", onChange = function(value)
          if type(value) == "table" then captureState = value; view.render() end
        end })
        captureDesktop.setVisible(noctalia.state.get("dashboard-visible") == true)
      end
    end
  end
  noctalia.state.watch("dashboard-visible", function(value)
    if monitor then monitor.setVisible(value == true) end
    if desktop then desktop.setVisible(value == true) end
    if captureDesktop then captureDesktop.setVisible(value == true) end
    view.update()
  end)
  noctalia.setUpdateInterval(kind == "header" and 1000 or (kind == "history" and 2000 or ((kind == "status" or kind == "controls") and 3000 or 30000)))
  view.update()
  return view
end

return Dashboard

local Globe = {}
local Geography = require("./geography.luau")
local mono = "DejaVu Sans Mono"
local cyan = "#6be4dd"
local muted = "#aec5cb"

local function label(value, size, color, width)
  return ui.label({ text = tostring(value), fontSize = size or 10, fontFamily = mono, color = color or muted, maxWidth = width, maxLines = 1, shadow = true })
end

local function button(value, width, callback, selected, enabled, tooltip, key)
  local allowed = enabled ~= false
  return ui.row({ key = key, width = width, height = 22, align = "center", justify = "center", fill = selected and "#6be4dd" or "#061b2260", border = "#5aa4ac90", radius = 0, opacity = allowed and 1 or 0.4, tooltip = tooltip or value, onClick = function() if allowed then callback() end end }, {
    label(value, 10, selected and "#051617" or cyan, math.max(1, width - 6)),
  })
end

function Globe.create(options)
  options = type(options) == "table" and options or {}
  local elapsed, rotation, budget = 0, 0, 0
  local visible, paused, hovering, choosing = false, false, false, false
  local page, countryPage, countryGroup = 0, 0, 1
  local pointerCountry, pointerFrame, renderedFrame = nil, nil, 0
  local snapshot = { stations = {}, country = "US", status = { state = "stopped", volume = 40 }, error = "" }
  local instance, radio = {}, nil

  local function changed()
    if type(options.onChange) == "function" then options.onChange() end
  end

  local loaded, Radio = pcall(require, "./radio_ui.luau")
  if loaded then radio = Radio.create({ onChange = function(value) if type(value) == "table" then snapshot = value; changed() end end }) end

  function instance.pointerLeave()
    local wasHovering = hovering
    hovering, pointerCountry, pointerFrame = false, nil, nil
    if wasHovering and visible then changed() end
  end

  function instance.setVisible(value)
    visible = value == true
    if not visible then instance.pointerLeave() end
    if radio then radio.setVisible(visible) end
  end

  function instance.update()
    if radio then
      local value = radio.update()
      if type(value) == "table" then snapshot = value end
    end
  end

  function instance.tick(deltaMs)
    if not visible then return end
    local delta = math.max(0, math.min(tonumber(deltaMs) or 0, 200)) / 1000
    elapsed = elapsed + delta
    if not paused and not hovering and not choosing then rotation = (rotation + delta * 3) % 48 end
    budget = budget + delta
    if budget >= 0.1 then budget = 0; changed() end
  end

  function instance.close()
    visible = false
    instance.pointerLeave()
    if radio then radio.close() end
  end

  local function selectCountry(country, recenter)
    if not visible or not country then return end
    page, choosing = 0, false
    if recenter and country[4] then rotation = math.floor(country[4] / 7.5 + 0.5) % 48 end
    if recenter then instance.pointerLeave() end
    if radio then radio.selectCountry(country[1]) end
    changed()
  end

  local function pointerMove(horizontal, vertical)
    if not visible or choosing then return end
    local succeeded, country = pcall(Geography.hit, horizontal, vertical, renderedFrame)
    if not succeeded then instance.pointerLeave(); return end
    local wasHovering = hovering
    local oldCountry = pointerCountry
    hovering = true
    pointerFrame = renderedFrame
    rotation = renderedFrame
    pointerCountry = country
    if not wasHovering or oldCountry ~= pointerCountry then changed() end
  end

  local function sphere(size)
    renderedFrame = math.floor(rotation) % 48
    local frame = renderedFrame
    local children = {}
    for index = 0, 47 do
      table.insert(children, ui.image({ key = "earth-frame-" .. tostring(index), path = string.format("assets/globe/frame-%02d.svg", index), width = size, height = size, opacity = index == frame and 1 or 0 }))
    end
    for index = 1, 9 do
      local angle = elapsed * (index % 2 == 0 and 0.34 or -0.24) + index * 2.1
      local tilt = math.rad(index % 2 == 0 and 35 or -24)
      local horizontal = math.cos(angle) * size * 0.45
      local vertical = math.sin(angle) * size * (index % 2 == 0 and 0.19 or 0.15)
      table.insert(children, ui.column({ key = "satellite-" .. tostring(index), width = size, height = size, align = "center", justify = "center" }, {
        ui.glyph({ name = "satellite", size = math.max(7, size * 0.038), color = index % 2 == 0 and "#9dd1f1" or cyan, opacity = 0.55 + 0.4 * (math.sin(angle) + 1) / 2, rotation = math.deg(angle), translateX = horizontal * math.cos(tilt) - vertical * math.sin(tilt), translateY = horizontal * math.sin(tilt) + vertical * math.cos(tilt) }),
      }))
    end
    local country = Geography.country(snapshot.country)
    local latitude, longitude = country and country[3], country and country[4]
    local status = type(snapshot.status) == "table" and snapshot.status or {}
    for _, station in ipairs(snapshot.stations or {}) do
      if station.id == status.station_id and type(station.latitude) == "number" and type(station.longitude) == "number" then latitude, longitude = station.latitude, station.longitude; break end
    end
    if latitude and longitude then
      local horizontal, vertical = Geography.project(longitude, latitude, frame)
      if horizontal then
        table.insert(children, ui.column({ key = "radio-region", width = size, height = size, align = "center", justify = "center" }, {
          ui.box({ width = 5, height = 5, radius = 3, fill = "#ffdf8a", translateX = (horizontal - 0.5) * size, translateY = (vertical - 0.5) * size }),
        }))
      end
    end
    table.insert(children, ui.graph({ key = "country-pointer", values = {}, width = size, height = size, color = "#00000000", fillOpacity = 0, lineWidth = 0, onPointerMove = pointerMove, onPointerLeave = options.onPointerLeave or instance.pointerLeave }))
    return ui.row({ key = "radio-earth", width = size, height = size, gap = -size, align = "center", onClick = function()
      if hovering and pointerFrame == renderedFrame then selectCountry(pointerCountry, false) end
    end }, children)
  end

  local function rotationControls(width)
    local function rotate(amount)
      if not visible then return end
      instance.pointerLeave()
      rotation = (math.floor(rotation) + amount) % 48
      changed()
    end
    return ui.row({ width = width, gap = 5, align = "center", justify = "center" }, {
      button("‹", 28, function() rotate(-4) end, false, true, "Rotate west 30 degrees", "rotate-west"),
      button(paused and "ROTATE" or "PAUSE", math.min(78, math.max(48, width - 76)), function() paused = not paused; changed() end, paused, true, "Pause or resume globe rotation", "rotate-toggle"),
      button("›", 28, function() rotate(4) end, false, true, "Rotate east 30 degrees", "rotate-east"),
    })
  end

  local function picker(width, height)
    local groups = { { "ALL", "A", "Z" }, { "A–F", "A", "F" }, { "G–L", "G", "L" }, { "M–R", "M", "R" }, { "S–Z", "S", "Z" } }
    local selectedGroup = groups[countryGroup]
    local filtered = {}
    for _, country in ipairs(Geography.countries) do
      local initial = string.upper(string.sub(country[2], 1, 1))
      if countryGroup == 1 or (initial >= selectedGroup[2] and initial <= selectedGroup[3]) then table.insert(filtered, country) end
    end
    local pageSize = math.max(1, math.floor((height - 107) / 26))
    local pageCount = math.max(1, math.ceil(#filtered / pageSize))
    countryPage = math.min(countryPage, pageCount - 1)
    local groupButtons, rows = {}, {}
    for index, group in ipairs(groups) do
      table.insert(groupButtons, button(group[1], math.max(20, (width - 12) / 5), function() countryGroup, countryPage = index, 0; changed() end, countryGroup == index, true, group[1], "country-group-" .. tostring(index)))
    end
    for index = countryPage * pageSize + 1, math.min(#filtered, (countryPage + 1) * pageSize) do
      local country = filtered[index]
      table.insert(rows, button(country[1] .. "  " .. country[2], width, function() selectCountry(country, true) end, snapshot.country == country[1], true, country[2], "country-choice-" .. country[1]))
    end
    return ui.column({ key = "country-picker", width = width, height = height, gap = 4 }, {
      ui.row({ gap = 4, align = "center" }, { label("250 COUNTRIES / TERRITORIES", width < 230 and 8 or 9, cyan, width - 44), ui.spacer({ flexGrow = 1 }), button("×", 26, function() choosing = false; changed() end, false, true, "Close country picker", "country-picker-close") }),
      ui.row({ gap = 3 }, groupButtons),
      ui.column({ gap = 4, height = pageSize * 26 - 4 }, rows),
      ui.row({ gap = 6, align = "center", justify = "center" }, {
        button("‹", 26, function() countryPage = math.max(0, countryPage - 1); changed() end, false, countryPage > 0, "Previous countries", "country-page-previous"),
        label(tostring(countryPage + 1) .. "/" .. tostring(pageCount), 10, muted),
        button("›", 26, function() countryPage = math.min(pageCount - 1, countryPage + 1); changed() end, false, countryPage + 1 < pageCount, "Next countries", "country-page-next"),
      }),
      label("Small islands: use this list.", 9, muted, width),
    })
  end

  function instance.render(width, height)
    local innerWidth = math.max(1, width - 20)
    local wide = width >= 500
    local compact = width < 300
    local bodyHeight = math.max(40, height - 46)
    local status = type(snapshot.status) == "table" and snapshot.status or {}
    local stations = type(snapshot.stations) == "table" and snapshot.stations or {}
    local country = Geography.country(snapshot.country)
    local globeSize = wide and math.min(300, bodyHeight - 44) or math.max(36, math.min(innerWidth, height - (compact and 184 or 204)))
    local panelWidth = wide and math.max(100, innerWidth - globeSize - 12) or innerWidth
    local stationCount = wide and math.max(1, math.floor((bodyHeight - 151) / 27)) or (compact and 1 or 2)
    local pageCount = math.max(1, math.ceil(#stations / stationCount))
    page = math.min(page, pageCount - 1)
    local stationRows = {}
    for index = page * stationCount + 1, math.min(#stations, (page + 1) * stationCount) do
      local station = stations[index]
      table.insert(stationRows, ui.row({ key = "station-" .. tostring(station.id), width = panelWidth, gap = 6, height = 23, align = "center", onClick = function() if visible and radio then radio.play(station.id) end end, tooltip = station.name or "Radio station" }, {
        ui.glyph({ name = status.station_id == station.id and status.state == "playing" and "volume" or "player-play", size = 13, color = cyan }),
        ui.label({ text = station.name or "Radio station", fontSize = 11, color = "#edf8f8", maxWidth = math.max(20, panelWidth - 25), maxLines = 1, shadow = true }),
      }))
    end
    if #stationRows == 0 then table.insert(stationRows, ui.label({ text = snapshot.station_message or (snapshot.loading and "Loading stations…" or "Choose a country to load stations."), fontSize = 10, maxWidth = panelWidth, maxLines = wide and 3 or 2, color = muted, shadow = true })) end
    local function choose()
      if not visible then return end
      choosing, countryPage = true, 0
      instance.pointerLeave()
      changed()
    end
    local countryButton = button((compact and (snapshot.country or "COUNTRY") or (country and country[2] or "Choose country")) .. "  ▾", panelWidth, choose, false, true, "Choose from all countries and territories", "country-picker-open")
    local navigation = {
      button("‹", 23, function() page = math.max(0, page - 1); changed() end, false, page > 0, "Previous stations"),
      label(tostring(page + 1) .. "/" .. tostring(pageCount), 9, muted),
      button("›", 23, function() page = math.min(pageCount - 1, page + 1); changed() end, false, page + 1 < pageCount, "Next stations"),
      ui.spacer({ flexGrow = 1 }),
    }
    if not compact and not wide then
      table.insert(navigation, button("−", 23, function() if visible and radio then radio.setVolume(math.max(0, (tonumber(status.volume) or 40) - 10)) end end))
      table.insert(navigation, label(tostring(status.volume or 40) .. "%", 9, muted))
      table.insert(navigation, button("+", 23, function() if visible and radio then radio.setVolume(math.min(100, (tonumber(status.volume) or 40) + 10)) end end))
    end
    table.insert(navigation, button(compact and "■" or "STOP", compact and 25 or 44, function() if visible and radio then radio.stop() end end, status.state == "playing" or status.state == "loading", true, "Stop radio"))
    local controls = { countryButton, ui.column({ height = stationCount * 27, gap = 4 }, stationRows), ui.row({ width = panelWidth, height = 22, gap = compact and 3 or 5, align = "center" }, navigation) }
    if wide then
      table.insert(controls, ui.row({ gap = 6, align = "center" }, {
        button("−", 25, function() if visible and radio then radio.setVolume(math.max(0, (tonumber(status.volume) or 40) - 10)) end end),
        label(tostring(status.volume or 40) .. "% VOLUME", 10, muted),
        button("+", 25, function() if visible and radio then radio.setVolume(math.min(100, (tonumber(status.volume) or 40) + 10)) end end),
      }))
      table.insert(controls, label(status.name or "Click a station to play.", 10, muted, panelWidth))
    end
    local notice = snapshot.error ~= "" and snapshot.error or status.error
    if wide then table.insert(controls, ui.label({ text = notice and notice ~= "" and notice or "Hover to pause · click a country\nNo autoplay. Ocean clicks do nothing.", fontSize = 9, color = notice and notice ~= "" and "#ec8e95" or muted, maxWidth = panelWidth, maxLines = 2, shadow = true })) end
    local hoverText = hovering and (pointerCountry and pointerCountry[2] or "Ocean / unmapped region") or "Click a country · hover pauses"
    local orbit = ui.column({ width = globeSize, gap = 4, align = "center" }, { sphere(globeSize), rotationControls(globeSize), label(hoverText, compact and 8 or 9, pointerCountry and cyan or muted, globeSize) })
    local body
    if wide then
      body = ui.row({ width = innerWidth, height = bodyHeight, gap = 12, align = "start" }, { orbit, choosing and picker(panelWidth, bodyHeight) or ui.column({ width = panelWidth, gap = 8 }, controls) })
    elseif choosing then
      body = picker(innerWidth, bodyHeight)
    else
      local stacked = { orbit }
      for _, control in ipairs(controls) do table.insert(stacked, control) end
      body = ui.column({ width = innerWidth, height = bodyHeight, gap = 5, align = "center" }, stacked)
    end
    return ui.column({ key = "world-radio", width = width, height = height, gap = 6, padding = 10, fill = "#06131b60", border = "#489b9b85", radius = 0, clip = true }, {
      ui.row({ gap = 6, height = 14, align = "center" }, { label("WORLD RADIO", compact and 9 or 11, "#edf8f8"), ui.spacer({ flexGrow = 1 }), label(string.upper(status.state or "stopped"), 8, cyan) }), body,
    })
  end

  return instance
end

return Globe

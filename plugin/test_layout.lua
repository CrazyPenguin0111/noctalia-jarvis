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

local function finite(value)
  return type(value) == "number" and value == value and value > -math.huge and value < math.huge
end

local function overlaps(first, second)
  return first.x < second.x + second.width and first.x + first.width > second.x
    and first.y < second.y + second.height and first.y + first.height > second.y
end

local function verifyGeometry(layout, screenWidth, screenHeight)
  local surfaceCount = 0
  for _ in pairs(layout.surfaces) do surfaceCount = surfaceCount + 1 end
  equal(surfaceCount, #surfaceNames, "surface count")
  local backdrop = layout.surfaces["dashboard-backdrop"]
  for _, identifier in ipairs(surfaceNames) do
    local surface = assert(layout.surfaces[identifier], "missing " .. identifier)
    for _, field in ipairs({ "x", "y", "width", "height" }) do
      assert(finite(surface[field]), identifier .. "." .. field .. " must be finite")
    end
    assert(surface.width > 0 and surface.height > 0, identifier .. " must have positive dimensions")
    assert(surface.x >= 0 and surface.y >= 0, identifier .. " starts outside the output")
    assert(surface.x + surface.width <= screenWidth, identifier .. " exceeds output width")
    assert(surface.y + surface.height <= screenHeight, identifier .. " exceeds output height")
    assert(surface.x >= backdrop.x and surface.y >= backdrop.y, identifier .. " starts outside backdrop")
    assert(surface.x + surface.width <= backdrop.x + backdrop.width, identifier .. " exceeds backdrop width")
    assert(surface.y + surface.height <= backdrop.y + backdrop.height, identifier .. " exceeds backdrop height")
  end
  for firstIndex, firstName in ipairs(surfaceNames) do
    for secondIndex = firstIndex + 1, #surfaceNames do
      local secondName = surfaceNames[secondIndex]
      if firstName ~= "dashboard-backdrop" and secondName ~= "dashboard-backdrop" then
        assert(not overlaps(layout.surfaces[firstName], layout.surfaces[secondName]), firstName .. " overlaps " .. secondName)
      end
    end
  end
  local core = layout.surfaces.hud
  equal(core.width, layout.iconSize, "core width")
  equal(core.height, layout.iconSize, "core height")
  equal(core.x, math.floor((screenWidth - layout.iconSize) / 2), "centered core x")
  equal(core.y, math.floor((screenHeight - layout.iconSize) / 2), "centered core y")
  equal(layout.fullWidth, layout.width * 2 + layout.centerWidth + 40, "full width")
  equal(layout.fullWidth, screenWidth - (screenWidth >= 1600 and 96 or 48), "fluid output width")
  equal(layout.surfaces["dashboard-history"].height, layout.historyHeight, "history height")
  equal(layout.surfaces["dashboard-status"].height, layout.rightToolsHeight, "status height")
  equal(layout.surfaces["dashboard-controls"].width, layout.width, "sidebar controls width")
  equal(layout.surfaces["dashboard-controls"].x, layout.surfaces["dashboard-history"].x, "controls docked left")
  equal(layout.surfaces["dashboard-globe"].x, layout.surfaces["dashboard-status"].x, "radio docked right")
  equal(layout.surfaces["dashboard-globe"].width, layout.width, "radio sidebar width")
  assert(layout.surfaces["dashboard-header"].y >= 48, "header must clear the shell bar")
  assert(layout.width <= 620, "side panels must remain bounded")
end

for _, dimensions in ipairs({
  { 800, 600 }, { 1024, 768 }, { 1280, 720 }, { 1366, 768 },
  { 1440, 900 }, { 1599, 900 }, { 1600, 900 }, { 1920, 1080 }, { 1921, 1081 }, { 2560, 1440 },
  { 3440, 1440 }, { 3840, 2160 }, { 1080, 1920 },
}) do
  for _, requested in ipairs({ 120, 320, 480 }) do
    test(string.format("geometry %dx%d icon %d", dimensions[1], dimensions[2], requested), function()
      local layout = Layout.compute(dimensions[1], dimensions[2], requested, true)
      verifyGeometry(layout, dimensions[1], dimensions[2])
      assert(layout.iconSize <= requested, "fitting must not enlarge the requested icon")
    end)
  end
end

test("default normal dimensions", function()
  local layout = Layout.compute(nil, nil, nil, true)
  verifyGeometry(layout, 1920, 1080)
  equal(layout.iconSize, 320)
  equal(layout.width, 437)
  equal(layout.centerWidth, 910)
  equal(layout.headerHeight, 52)
  equal(layout.greetingHeight, 72)
  equal(layout.controlsHeight, 256)
  equal(layout.historyHeight, 411)
  equal(layout.height, 673)
  equal(layout.compact, false)
end)

test("compact screen fits large icon and smaller panels", function()
  local layout = Layout.compute(800, 600, 480, true)
  verifyGeometry(layout, 800, 600)
  equal(layout.compact, true)
  equal(layout.headerHeight, 44)
  equal(layout.greetingHeight, 60)
  equal(layout.controlsHeight, 196)
  assert(layout.iconSize < 480)
  equal(layout.height, 472)
  equal(layout.radioHeight, 276)
end)

test("invalid dimensions and icon sizes use safe defaults", function()
  for _, value in ipairs({ false, {}, "not a number", 0, -1, math.huge, -math.huge, 0 / 0 }) do
    local layout = Layout.compute(value, value, value, true)
    verifyGeometry(layout, 1920, 1080)
    equal(layout.iconSize, 320)
  end
end)

test("numeric settings normalize and clamp", function()
  local layout = Layout.compute("1920.8", "1080.9", "320.9", true)
  verifyGeometry(layout, 1920, 1080)
  equal(layout.iconSize, 320)
  equal(Layout.compute(1920, 1080, 1, true).iconSize, 120)
  equal(Layout.compute(1920, 1080, 9000, true).iconSize, 480)
end)

test("icon-only layout keeps requested core centered without panel fitting", function()
  local layout = Layout.compute(800, 600, 480, false)
  equal(layout.iconSize, 480)
  equal(layout.surfaces.hud.x, 160)
  equal(layout.surfaces.hud.y, 60)
  local fitted = Layout.compute(320, 240, 480, false)
  equal(fitted.iconSize, 192)
  equal(fitted.surfaces.hud.x, 64)
  equal(fitted.surfaces.hud.y, 24)
end)

test("radio globe stays in the right sidebar at every output width", function()
  local wide = Layout.compute(3413, 960, 480, true)
  verifyGeometry(wide, 3413, 960)
  equal(wide.radioWidth, 620)
  equal(wide.radioHeight, 390)
  equal(wide.surfaces["dashboard-globe"].x, 2745)
  equal(wide.surfaces["dashboard-globe"].y, 426)
  equal(wide.surfaces.hud.width, 480)
  local compact = Layout.compute(1600, 1000, 480, true)
  verifyGeometry(compact, 1600, 1000)
  equal(compact.radioWidth, 360)
  equal(compact.radioHeight, 390)
end)

test("all utilities leave the centered reactor column clear", function()
  local layout = Layout.compute(3413, 960, 480, true)
  local core = layout.surfaces.hud
  for _, name in ipairs({ "dashboard-history", "dashboard-controls", "dashboard-status", "dashboard-globe" }) do
    local surface = layout.surfaces[name]
    assert(surface.x + surface.width <= core.x or surface.x >= core.x + core.width, name .. " intrudes into the reactor column")
  end
  equal(layout.monitorHeight + layout.notificationHeight + 6, layout.historyHeight)
  equal(layout.usageHeight + layout.clipboardHeight + 6, layout.controlsHeight)
end)

io.write(string.format("Layout tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

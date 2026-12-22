local directory = arg[0]:match("^(.*[/\\])") or "./"
local uiMock = setmetatable({}, { __index = function(_, name)
  return function(properties, children) return { kind = name, props = properties, children = children or {} } end
end })
local environment = setmetatable({
  ui = uiMock,
  math = setmetatable({ clamp = function(value, minimum, maximum) return math.min(maximum, math.max(minimum, value)) end }, { __index = math }),
}, { __index = _G })
local Jarvis = assert(loadfile(directory .. "common.luau", "t", environment))()
local samples = 0
local arcs = 0
local function near(actual, expected, tolerance, message)
  assert(math.abs(actual - expected) <= tolerance, message or "geometry differs")
end
for _, size in ipairs({ 76, 120, 320, 476, 480 }) do
  for _, phase in ipairs({ "idle", "listening", "thinking", "speaking", "confirming", "error" }) do
    for step = 0, 24 do
      local tree = Jarvis.reactor({ phase = phase, level = step / 24 }, step * 0.4, size, true)
      assert(tree.props.width == size and tree.props.height == size and tree.props.gap == -size)
      local rings = {}
      for _, node in ipairs(tree.children) do
        assert(node.props.width == size and node.props.height == size, "every ring must share square bounds")
        assert(node.props.translateX == nil and node.props.translateY == nil, "rings must retain a shared center")
        assert(node.props.scaleX == nil and node.props.scaleY == nil, "rings must not stretch into ellipses")
        if node.kind == "image" then assert(node.props.fit == "contain") end
        if node.props.key == "reactor-glass" then assert(node.props.path == "assets/reactor-base-aligned.svg") end
        if node.props.key == "reactor-ticks" then assert(node.props.path == "assets/reactor-sectors.svg") end
        if node.kind == "ring" then
          assert(not rings[node.props.key], "duplicate core ring")
          rings[node.props.key] = node.props
          assert(node.props.progress == 1 and node.props.track == "#00000000", "core rings must be continuous")
          assert(node.props.rotation == nil, "the continuous outline must not rotate")
        else
          assert(node.props.scale == nil, "vector artwork must not acquire a second scale")
        end
        if node.props.opacity then assert(node.props.opacity >= 0 and node.props.opacity <= 1) end
      end
      local ringCount = 0
      for _ in pairs(rings) do ringCount = ringCount + 1 end
      assert(ringCount == 2, "the core requires exactly one halo and one crisp outline")
      local halo = assert(rings["core-light"])
      local edge = assert(rings["core-edge"])
      assert(edge.scale == 0.55)
      assert(halo.fill == "#75eaff40" and edge.fill == Jarvis.accent({ phase = phase }))
      near(halo.thickness / size, 0.024, 1e-12, "halo width must scale proportionally")
      near(edge.thickness / size, 0.012, 1e-12, "outline width must scale proportionally")
      local haloOuter = halo.scale / 2
      local edgeOuter = edge.scale / 2
      local haloInner = (0.5 - halo.thickness / size) * halo.scale
      local edgeInner = (0.5 - edge.thickness / size) * edge.scale
      local haloCenter = (haloInner + haloOuter) / 2
      local edgeCenter = (edgeInner + edgeOuter) / 2
      near(haloCenter, edgeCenter, 1e-12, "halo and outline must share the same stroke centerline")
      near(haloOuter - edgeOuter, edgeInner - haloInner, 1e-12, "halo must extend equally inside and outside the outline")
      assert(edgeInner > 125.5 / 480 and haloInner > 125.5 / 480, "core must remain separate from inner SVG ticks")
      assert(haloOuter > edgeOuter and haloOuter < 141.5 / 480, "halo must fit inside the surrounding ring")
      samples = samples + 1
    end
  end
end
for _, name in ipairs({ "base-aligned", "rotor", "sectors" }) do
  local handle = assert(io.open(directory .. "assets/reactor-" .. name .. ".svg"))
  local source = handle:read("a")
  handle:close()
  assert(source:find('viewBox="0 0 480 480"', 1, true))
  assert(not source:find("stroke-dasharray", 1, true), "repeating segments use exact angular geometry, not mismatched circumference dashes")
  if name == "sectors" then
    local sectorCount = 0
    local tickCount = 0
    local centers = {}
    local function angle(horizontal, vertical)
      return math.deg(math.atan(vertical - 240, horizontal - 240)) % 360
    end
    for attributes in source:gmatch("<path ([^>]+)") do
      local path = assert(attributes:match('d="([^"]+)"'))
      if path:sub(-1) == "Z" then
        sectorCount = sectorCount + 1
        assert(attributes:find('fill="#5ceaff"', 1, true) and attributes:find('fill-opacity=".32"', 1, true), "all sectors must have the same solid fill")
        assert(not attributes:find("stroke", 1, true), "sector hairline borders produce uneven filtered edges")
        local numbers = {}
        for number in path:gmatch("%-?%d+%.?%d*") do table.insert(numbers, assert(tonumber(number))) end
        assert(#numbers == 18 and numbers[3] == 155 and numbers[4] == 155 and numbers[12] == 145 and numbers[13] == 145, "sectors must retain their 145–155 annulus")
        assert(numbers[5] == 0 and numbers[6] == 0 and numbers[7] == 1 and numbers[14] == 0 and numbers[15] == 0 and numbers[16] == 0, "sector arcs must follow opposite circular directions")
        local first = angle(numbers[1], numbers[2])
        local last = angle(numbers[8], numbers[9])
        near((last - first) % 360, 3, 0.0001, "every sector must span three degrees")
        near((angle(numbers[10], numbers[11]) - angle(numbers[17], numbers[18])) % 360, 3, 0.0001, "inner and outer sector edges must match")
        centers[sectorCount] = (first + 1.5) % 360
      else
        tickCount = tickCount + 1
      end
    end
    assert(sectorCount == 72 and tickCount == 120, "preserve every sector and decorative tick")
    for index, center in ipairs(centers) do
      near((centers[index % #centers + 1] - center) % 360, 5, 0.0001, "every sector requires an equal two-degree gap, including wraparound")
    end
  end
  for attributes in source:gmatch("<circle ([^>]+)") do
    assert(attributes:find('cx="240"', 1, true) and attributes:find('cy="240"', 1, true), "circle is not concentric")
    local radius = assert(tonumber(attributes:match('r="([^"]+)"')))
    local stroke = tonumber(attributes:match('stroke%-width="([^"]+)"'))
    if stroke and attributes:find('stroke="', 1, true) then
      assert(radius + stroke / 2 < 126 or radius - stroke / 2 > 137, "SVG stroke adds an extra outline beside the native core annulus")
    end
  end
  for path in source:gmatch('<path d="([^"]+)"') do
    local previous = nil
    for command, parameters in path:gmatch("([MLAZ])([^MLAZ]*)") do
      local numbers = {}
      for number in parameters:gmatch("%-?%d+%.?%d*") do table.insert(numbers, assert(tonumber(number))) end
      if command == "M" or command == "L" then
        assert(#numbers == 2)
        previous = { numbers[1], numbers[2] }
      elseif command == "A" then
        assert(#numbers == 7 and previous and numbers[1] == numbers[2], "arc must be circular")
        local destination = { numbers[6], numbers[7] }
        for _, point in ipairs({ previous, destination }) do
          local radius = math.sqrt((point[1] - 240) ^ 2 + (point[2] - 240) ^ 2)
          near(radius, numbers[1], 0.0001, "arc endpoint does not share the reactor center")
        end
        previous = destination
        arcs = arcs + 1
      end
    end
  end
end
assert(arcs == 164, "all rotor and segmented-band arcs must be checked")
io.write(string.format("Reactor tests: %d animation samples, 3 vector assets and %d concentric arcs passed\n", samples, arcs))

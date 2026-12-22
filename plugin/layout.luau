local Layout = {}

local function positive(value, fallback)
  local converted = tonumber(value)
  if not converted or converted ~= converted or converted <= 0 or converted == math.huge then
    return fallback
  end
  return math.floor(converted)
end

function Layout.compute(outputWidth, outputHeight, requestedIconSize, dashboardEnabled)
  local screenWidth = positive(outputWidth, 1920)
  local screenHeight = positive(outputHeight, 1080)
  local requested = math.max(120, math.min(480, positive(requestedIconSize, 320)))
  local compact = screenHeight < 800
  local headerHeight = compact and 44 or 52
  local greetingHeight = compact and 60 or 72
  local verticalGap = compact and 12 or 16
  local gutter = 20
  local edge = 24
  local headerTop = compact and 48 or 56
  local horizontalEdge = screenWidth >= 1600 and 48 or 24
  local availableWidth = math.max(1, screenWidth - horizontalEdge * 2)
  local sideWidth = math.min(620, math.floor(availableWidth * 0.24))
  local centerWidth = availableWidth - sideWidth * 2 - gutter * 2
  centerWidth = math.max(1, centerWidth)
  local availableIcon = math.min(screenWidth, screenHeight) - edge * 2
  if dashboardEnabled then
    local upperSpace = headerHeight + greetingHeight + verticalGap * 2
    availableIcon = math.min(centerWidth - 60, screenHeight - 2 * (upperSpace + headerTop))
  end
  local iconSize = math.max(1, math.floor(math.min(requested, availableIcon)))
  local centerX = screenWidth / 2
  local centerY = screenHeight / 2
  local coreTop = math.floor(centerY - iconSize / 2)
  local greetingTop = coreTop - verticalGap - greetingHeight
  local sidebarTop = headerTop + headerHeight + verticalGap
  local sidebarAvailable = math.max(1, screenHeight - edge - sidebarTop)
  local leftHeight = math.min(673, sidebarAvailable)
  local dense = leftHeight < 600
  local notificationHeight = dense and 100 or 125
  local usageHeight = dense and 90 or 125
  local clipboardHeight = dense and 100 or 125
  local controlsHeight = usageHeight + clipboardHeight + 6
  local monitorHeight = leftHeight - notificationHeight - controlsHeight - 12
  local historyHeight = monitorHeight + notificationHeight + 6
  local toolsRowHeight = sideWidth >= 560 and 145 or 125
  local rightToolsHeight = sideWidth < 300 and 190 or toolsRowHeight * 2 + 6
  local radioHeight = math.min(390, math.max(1, sidebarAvailable - rightToolsHeight - 6))
  local rightHeight = rightToolsHeight + radioHeight + 6
  local sideHeight = math.max(leftHeight, rightHeight)
  local fullWidth = sideWidth * 2 + centerWidth + gutter * 2
  local fullLeft = math.floor(centerX - fullWidth / 2)
  local middleLeft = fullLeft + sideWidth + gutter
  local rightLeft = middleLeft + centerWidth + gutter
  local totalHeight = math.max(sidebarTop + sideHeight, coreTop + iconSize) - headerTop

  local function bounds(left, top, width, height)
    return { x = left, y = top, width = width, height = height }
  end

  return {
    width = sideWidth,
    height = sideHeight,
    centerWidth = centerWidth,
    fullWidth = fullWidth,
    headerHeight = headerHeight,
    greetingHeight = greetingHeight,
    controlsHeight = controlsHeight,
    historyHeight = historyHeight,
    monitorHeight = monitorHeight,
    notificationHeight = notificationHeight,
    usageHeight = usageHeight,
    clipboardHeight = clipboardHeight,
    leftHeight = leftHeight,
    rightToolsHeight = rightToolsHeight,
    toolsRowHeight = toolsRowHeight,
    totalHeight = totalHeight,
    backdropWidth = fullWidth + 24,
    backdropHeight = totalHeight + 24,
    iconSize = iconSize,
    compact = compact,
    radioWidth = sideWidth,
    radioHeight = radioHeight,
    globeWidth = sideWidth,
    globeHeight = radioHeight,
    surfaces = {
      hud = bounds(math.floor(centerX - iconSize / 2), coreTop, iconSize, iconSize),
      ["dashboard-backdrop"] = bounds(fullLeft - 12, headerTop - 12, fullWidth + 24, totalHeight + 24),
      ["dashboard-header"] = bounds(fullLeft, headerTop, fullWidth, headerHeight),
      ["dashboard-greeting"] = bounds(middleLeft, greetingTop, centerWidth, greetingHeight),
      ["dashboard-history"] = bounds(fullLeft, sidebarTop, sideWidth, historyHeight),
      ["dashboard-status"] = bounds(rightLeft, sidebarTop, sideWidth, rightToolsHeight),
      ["dashboard-controls"] = bounds(fullLeft, sidebarTop + historyHeight + 6, sideWidth, controlsHeight),
      ["dashboard-globe"] = bounds(rightLeft, sidebarTop + rightToolsHeight + 6, sideWidth, radioHeight),
    },
  }
end

return Layout

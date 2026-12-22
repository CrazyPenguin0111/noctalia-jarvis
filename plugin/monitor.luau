local Monitor = {}

local function numeric(value)
  if type(value) == "number" and value == value and value >= 0 and value < math.huge then return value end
  return nil
end

local function percent(value)
  value = numeric(value)
  return value and value <= 100 and value or nil
end

local function native(method, ...)
  if type(noctalia[method]) ~= "function" then return nil end
  local success, result = pcall(noctalia[method], ...)
  return success and result or nil
end

local function tableValue(value)
  return type(value) == "table" and value or {}
end

local function bytes(value)
  value = numeric(value)
  if value == nil then return "—" end
  for _, unit in ipairs({ "B", "KiB", "MiB", "GiB", "TiB" }) do
    if value < 1024 or unit == "TiB" then return string.format(value < 10 and "%.1f %s" or "%.0f %s", value, unit) end
    value = value / 1024
  end
end

local function rate(value)
  return value == nil and "—" or bytes(value) .. "/s"
end

local function normalized(history, maximum, available)
  local result = {}
  if not available then return result end
  for _, value in ipairs(history) do table.insert(result, maximum > 0 and math.min(1, value / maximum) or 0) end
  return result
end

local function metric(value, detail, history)
  return {
    percent = value,
    primary = value ~= nil and string.format("%.0f%%", value) or "Unavailable",
    detail = detail,
    history = normalized(history, 100, value ~= nil),
  }
end

function Monitor.create(options)
  options = tableValue(options)
  local path = options.storagePath
  if type(path) ~= "string" or (path:sub(1, 1) ~= "/" and path:sub(1, 2) ~= "~/") then path = "/" end
  local visible = false
  local gpuRequested = false
  local lastSample = nil
  local lastDiskSample = nil
  local histories = { cpu = {}, ram = {}, gpu = {}, storage = {}, network = {}, receive = {}, transmit = {} }
  local snapshot = {}
  local instance = {}

  local function append(name, value)
    if value == nil then return end
    table.insert(histories[name], value)
    if #histories[name] > 60 then table.remove(histories[name], 1) end
  end

  local function requestGpu()
    if visible and not gpuRequested then gpuRequested = native("setGpuMonitoring", true) == true end
  end

  local function build(stats, disk)
    local cpu = tableValue(stats.cpu)
    local ram = tableValue(stats.ram)
    local gpu = tableValue(stats.gpu)
    local network = tableValue(stats.net)
    local cpuPercent = percent(cpu.usagePercent)
    local ramPercent = percent(ram.usagePercent)
    local gpuPercent = percent(gpu.usagePercent)
    local storagePercent = percent(disk.usagePercent)
    local receive = numeric(network.rxBytesPerSec)
    local transmit = numeric(network.txBytesPerSec)
    local combined = receive ~= nil and transmit ~= nil and receive + transmit or nil
    local sampledAt = numeric(stats.sampledAtMs)
    if sampledAt ~= nil and sampledAt ~= lastSample then
      lastSample = sampledAt
      append("cpu", cpuPercent)
      append("ram", ramPercent)
      append("gpu", gpuPercent)
      append("network", combined)
      append("receive", receive)
      append("transmit", transmit)
    end
    local diskSample = sampledAt or numeric(native("nowMs"))
    if diskSample ~= nil and diskSample ~= lastDiskSample then
      lastDiskSample = diskSample
      append("storage", storagePercent)
    end
    local cpuDetails = {}
    if numeric(cpu.tempC) then table.insert(cpuDetails, string.format("%.0f°C", cpu.tempC)) end
    if numeric(cpu.freqMhz) then table.insert(cpuDetails, string.format("%.2f GHz", cpu.freqMhz / 1000)) end
    local gpuDetails = {}
    if numeric(gpu.tempC) then table.insert(gpuDetails, string.format("%.0f°C", gpu.tempC)) end
    if numeric(gpu.vramUsedBytes) and numeric(gpu.vramTotalBytes) then
      table.insert(gpuDetails, bytes(gpu.vramUsedBytes) .. " / " .. bytes(gpu.vramTotalBytes) .. " VRAM")
    end
    local ramDetail = numeric(ram.usedMb) and numeric(ram.totalMb)
      and bytes(ram.usedMb * 1048576) .. " / " .. bytes(ram.totalMb * 1048576) or "Memory sample unavailable"
    local storageDetail = numeric(disk.freeBytes) and numeric(disk.totalBytes)
      and bytes(disk.freeBytes) .. " free / " .. bytes(disk.totalBytes) or "Storage sample unavailable"
    local peak = 0
    for _, series in ipairs({ histories.network, histories.receive, histories.transmit }) do
      for _, value in ipairs(series) do peak = math.max(peak, value) end
    end
    snapshot = {
      visible = visible,
      sampledAtMs = sampledAt,
      cpu = metric(cpuPercent, #cpuDetails > 0 and table.concat(cpuDetails, " · ") or "Temperature / frequency unavailable", histories.cpu),
      ram = metric(ramPercent, ramDetail, histories.ram),
      gpu = metric(gpuPercent, #gpuDetails > 0 and table.concat(gpuDetails, " · ") or "Waiting for an available GPU probe", histories.gpu),
      storage = metric(storagePercent, path .. " · " .. storageDetail, histories.storage),
      network = {
        primary = receive == nil and transmit == nil and "Unavailable" or "↓ " .. rate(receive) .. "  ↑ " .. rate(transmit),
        detail = (receive ~= nil or transmit ~= nil) and "Recent peak " .. rate(peak) .. " · auto-scaled" or "Network sample unavailable",
        rxBytesPerSec = receive,
        txBytesPerSec = transmit,
        scaleBytesPerSec = (receive ~= nil or transmit ~= nil) and peak or nil,
        history = normalized(histories.network, peak, combined ~= nil),
        rxHistory = normalized(histories.receive, peak, receive ~= nil),
        txHistory = normalized(histories.transmit, peak, transmit ~= nil),
      },
    }
    snapshot.cpu.tempC = numeric(cpu.tempC)
    snapshot.cpu.freqMhz = numeric(cpu.freqMhz)
    snapshot.ram.usedMb = numeric(ram.usedMb)
    snapshot.ram.totalMb = numeric(ram.totalMb)
    snapshot.gpu.tempC = numeric(gpu.tempC)
    snapshot.gpu.vramUsedBytes = numeric(gpu.vramUsedBytes)
    snapshot.gpu.vramTotalBytes = numeric(gpu.vramTotalBytes)
    snapshot.storage.path = path
    snapshot.storage.totalBytes = numeric(disk.totalBytes)
    snapshot.storage.freeBytes = numeric(disk.freeBytes)
    snapshot.storage.availableBytes = numeric(disk.availableBytes)
    snapshot.storage.freePercent = storagePercent ~= nil and 100 - storagePercent or nil
    return snapshot
  end

  function instance.setVisible(value)
    visible = value == true
    if not visible and gpuRequested then
      native("setGpuMonitoring", false)
      gpuRequested = false
    end
    requestGpu()
    snapshot.visible = visible
  end

  function instance.update()
    if not visible then return snapshot end
    requestGpu()
    local stats = tableValue(native("systemStats"))
    if numeric(stats.sampledAtMs) == nil then stats = {} end
    return build(stats, tableValue(native("diskStats", path)))
  end

  function instance.close()
    instance.setVisible(false)
  end

  build({}, {})
  return instance
end

return Monitor

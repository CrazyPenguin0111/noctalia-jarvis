local directory = arg[0]:match("^(.*[/\\])") or "./"
local passed = 0
local failed = 0

local function equal(actual, expected, label)
  assert(actual == expected, (label or "value") .. ": expected " .. tostring(expected) .. ", got " .. tostring(actual))
end

local function test(name, callback)
  local success, message = xpcall(callback, debug.traceback)
  if success then passed = passed + 1 else
    failed = failed + 1
    io.stderr:write("FAIL " .. name .. "\n" .. message .. "\n")
  end
end

local function fixture(options)
  local host = { gpuCalls = {}, statsCalls = 0, diskCalls = 0, time = 1000, available = true }
  host.stats = {
    sampledAtMs = 1000,
    cpu = { usagePercent = 25, tempC = 48, freqMhz = 2400 },
    ram = { usagePercent = 50, usedMb = 8192, totalMb = 16384 },
    gpu = { usagePercent = 10, tempC = 40, vramUsedBytes = 1073741824, vramTotalBytes = 4294967296 },
    net = { rxBytesPerSec = 3000, txBytesPerSec = 1000 },
  }
  host.disk = { usagePercent = 75, totalBytes = 4000, freeBytes = 1000, availableBytes = 900 }
  local native = {
    nowMs = function() return host.time end,
    setGpuMonitoring = function(enabled) table.insert(host.gpuCalls, enabled); return host.available end,
    systemStats = function() host.statsCalls = host.statsCalls + 1; return host.stats end,
    diskStats = function(path) host.diskCalls = host.diskCalls + 1; host.path = path; return host.disk end,
    cpuCores = function() error("Per-core probing is not needed") end,
  }
  local environment = setmetatable({ noctalia = native }, { __index = _G })
  local Monitor = assert(loadfile(directory .. "monitor.luau", "t", environment))()
  host.instance = Monitor.create(options)
  host.native = native
  return host
end

test("hidden monitor never enables probes and closes idempotently", function()
  local host = fixture()
  local snapshot = host.instance.update()
  equal(snapshot.visible, false)
  equal(snapshot.cpu.percent, nil)
  equal(#host.gpuCalls, 0)
  equal(host.statsCalls, 0)
  equal(host.diskCalls, 0)
  host.instance.close()
  equal(#host.gpuCalls, 0)
end)

test("GPU request follows visible lifecycle without accumulating", function()
  local host = fixture()
  host.instance.setVisible(true)
  host.instance.setVisible(true)
  host.instance.update()
  equal(#host.gpuCalls, 1)
  equal(host.gpuCalls[1], true)
  equal(host.statsCalls, 1)
  equal(host.diskCalls, 1)
  host.instance.setVisible(false)
  host.instance.update()
  host.instance.close()
  equal(#host.gpuCalls, 2)
  equal(host.gpuCalls[2], false)
  equal(host.statsCalls, 1)
  equal(host.diskCalls, 1)
end)

test("GPU acquisition retries when service becomes available", function()
  local host = fixture()
  host.available = false
  host.instance.setVisible(true)
  host.instance.update()
  equal(#host.gpuCalls, 2)
  host.available = true
  host.instance.update()
  host.instance.update()
  equal(#host.gpuCalls, 3)
  host.instance.close()
  equal(host.gpuCalls[4], false)
end)

test("real metrics preserve reported units and nullable network utilization", function()
  local host = fixture({ storagePath = "~/" })
  host.instance.setVisible(true)
  local snapshot = host.instance.update()
  equal(snapshot.cpu.percent, 25)
  equal(snapshot.cpu.history[1], 0.25)
  equal(snapshot.cpu.tempC, 48)
  equal(snapshot.cpu.freqMhz, 2400)
  equal(snapshot.ram.primary, "50%")
  equal(snapshot.ram.usedMb, 8192)
  equal(snapshot.gpu.percent, 10)
  equal(snapshot.gpu.vramTotalBytes, 4294967296)
  equal(snapshot.storage.percent, 75)
  equal(snapshot.storage.freePercent, 25)
  equal(snapshot.storage.freeBytes, 1000)
  equal(snapshot.storage.availableBytes, 900)
  equal(host.path, "~/")
  equal(snapshot.network.percent, nil)
  equal(snapshot.network.rxBytesPerSec, 3000)
  equal(snapshot.network.txBytesPerSec, 1000)
  equal(snapshot.network.scaleBytesPerSec, 4000)
  equal(snapshot.network.history[1], 1)
  equal(snapshot.network.rxHistory[1], 0.75)
  equal(snapshot.network.txHistory[1], 0.25)
  assert(snapshot.network.detail:find("auto%-scaled"))
end)

test("unavailable and uninitialized metrics never become fake zeroes", function()
  local host = fixture()
  host.instance.setVisible(true)
  host.stats = nil
  host.disk = nil
  local snapshot = host.instance.update()
  for _, name in ipairs({ "cpu", "ram", "gpu", "storage", "network" }) do
    equal(snapshot[name].primary, "Unavailable", name)
    equal(snapshot[name].percent, nil, name)
    equal(#snapshot[name].history, 0, name)
  end
  host.stats = { cpu = { usagePercent = 0 }, net = { rxBytesPerSec = 0, txBytesPerSec = 0 } }
  snapshot = host.instance.update()
  equal(snapshot.cpu.percent, nil)
  equal(snapshot.network.rxBytesPerSec, nil)
end)

test("genuine idle zero is retained as a measured value", function()
  local host = fixture()
  host.stats.cpu.usagePercent = 0
  host.stats.net = { rxBytesPerSec = 0, txBytesPerSec = 0 }
  host.instance.setVisible(true)
  local snapshot = host.instance.update()
  equal(snapshot.cpu.primary, "0%")
  equal(snapshot.cpu.history[1], 0)
  equal(snapshot.network.rxBytesPerSec, 0)
  equal(snapshot.network.scaleBytesPerSec, 0)
  equal(snapshot.network.history[1], 0)
end)

test("history is bounded deduplicated and returned without mutable aliases", function()
  local host = fixture()
  host.instance.setVisible(true)
  local snapshot = host.instance.update()
  snapshot.cpu.history[1] = 999
  snapshot = host.instance.update()
  equal(#snapshot.cpu.history, 1)
  equal(snapshot.cpu.history[1], 0.25)
  for number = 1, 100 do
    host.stats.sampledAtMs = 1000 + number
    host.stats.cpu.usagePercent = number
    snapshot = host.instance.update()
  end
  equal(#snapshot.cpu.history, 60)
  equal(snapshot.cpu.history[1], 0.41)
  equal(snapshot.cpu.history[60], 1)
  equal(#snapshot.storage.history, 60)
  equal(#snapshot.network.history, 60)
end)

test("malformed sensors and unsupported native methods fail gracefully", function()
  local host = fixture({ storagePath = "relative/path" })
  host.stats.cpu.usagePercent = 0 / 0
  host.stats.ram.usagePercent = 101
  host.stats.gpu.usagePercent = -1
  host.stats.net.rxBytesPerSec = math.huge
  host.stats.net.txBytesPerSec = "1000"
  host.disk.usagePercent = false
  host.instance.setVisible(true)
  local snapshot = host.instance.update()
  equal(host.path, "/")
  for _, name in ipairs({ "cpu", "ram", "gpu", "storage", "network" }) do equal(snapshot[name].percent, nil) end
  equal(snapshot.network.rxBytesPerSec, nil)
  equal(snapshot.network.txBytesPerSec, nil)
  host.native.systemStats = function() error("Monitor unavailable") end
  host.native.diskStats = nil
  snapshot = host.instance.update()
  equal(snapshot.cpu.primary, "Unavailable")
  equal(snapshot.storage.primary, "Unavailable")
end)

io.write(string.format("Monitor tests: %d passed, %d failed\n", passed, failed))
if failed > 0 then os.exit(1) end

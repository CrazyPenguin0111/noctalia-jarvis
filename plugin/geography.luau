local data = require("./geography_data.luau")
local Geography = { countries = data.countries }
local byCode = {}
local tilt = math.rad(12)
local cosine, sine = math.cos(tilt), math.sin(tilt)
local latitudeBands = {}

for _, country in ipairs(data.countries) do byCode[country[1]] = country end

function Geography.country(code)
  return byCode[code]
end

local function inside(longitude, latitude, polygon)
  local edges = polygon[7]
  if not edges then
    edges = {}
    for coordinate in string.gmatch(polygon[6], "[^,]+") do table.insert(edges, tonumber(coordinate)) end
    polygon[7] = edges
  end
  local contained = false
  for index = 1, #edges, 4 do
    local previousX, previousY = edges[index], edges[index + 1]
    local currentX, currentY = edges[index + 2], edges[index + 3]
    if (currentY > latitude) ~= (previousY > latitude) then
      local crossing = (previousX - currentX) * (latitude - currentY) / (previousY - currentY) + currentX
      if longitude < crossing then contained = not contained end
    end
  end
  return contained
end

function Geography.lookup(longitude, latitude)
  if type(longitude) ~= "number" or type(latitude) ~= "number" or longitude ~= longitude or latitude ~= latitude or math.abs(latitude) > 90 or math.abs(longitude) > 180 then return nil end
  local band = math.min(179, math.floor(latitude + 90))
  local column = math.min(71, math.floor((longitude + 180) / 5))
  local region = latitudeBands[band]
  if not region then
    region = require(string.format("./geography_bands/band-%03d.luau", band))
    latitudeBands[band] = region
  end
  local candidates = region.cells[column]
  if not candidates then return nil end
  for _, identifier in ipairs(candidates) do
    local polygon = region.polygons[identifier]
    if latitude >= polygon[3] and latitude <= polygon[5] then
      local shifted = longitude + 360 * math.floor(((polygon[2] + polygon[4]) / 2 - longitude) / 360 + 0.5)
      if shifted >= polygon[2] and shifted <= polygon[4] and inside(shifted, latitude, polygon) then return byCode[polygon[1]] end
    end
  end
  return nil
end

function Geography.project(longitude, latitude, frame)
  longitude, latitude = math.rad(longitude - frame * 7.5), math.rad(latitude)
  local horizontal = math.cos(latitude) * math.sin(longitude)
  local vertical = math.sin(latitude) * cosine - math.cos(latitude) * math.cos(longitude) * sine
  local depth = math.sin(latitude) * sine + math.cos(latitude) * math.cos(longitude) * cosine
  if depth <= 0 then return nil end
  return 0.5 + horizontal * 0.3775, 0.5 - vertical * 0.3775
end

function Geography.unproject(horizontal, vertical, frame)
  horizontal, vertical = tonumber(horizontal), tonumber(vertical)
  if not horizontal or not vertical or horizontal ~= horizontal or vertical ~= vertical then return nil end
  local projectedX, projectedY = (horizontal - 0.5) / 0.3775, (0.5 - vertical) / 0.3775
  local squared = projectedX * projectedX + projectedY * projectedY
  if squared > 1 then return nil end
  local depth = math.sqrt(1 - squared)
  local latitude = math.deg(math.asin(math.max(-1, math.min(1, projectedY * cosine + depth * sine))))
  local longitude = math.deg(math.atan2(projectedX, depth * cosine - projectedY * sine)) + frame * 7.5
  return (longitude + 180) % 360 - 180, latitude
end

function Geography.hit(horizontal, vertical, frame)
  local longitude, latitude = Geography.unproject(horizontal, vertical, frame)
  if longitude == nil then return nil end
  return Geography.lookup(longitude, latitude)
end

return Geography

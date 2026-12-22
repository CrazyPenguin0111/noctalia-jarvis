import gzip
import json
from math import cos, floor, radians, sin
from pathlib import Path


ROOT = Path(__file__).parent
ASSETS = ROOT / "assets" / "globe"


def simplify(points, tolerance=0.035):
    if len(points) < 5:
        return points
    first, last = points[0], points[-1]
    delta_x, delta_y = last[0] - first[0], last[1] - first[1]
    length = delta_x * delta_x + delta_y * delta_y
    maximum, selected = 0, 0
    for index, point in enumerate(points[1:-1], 1):
        fraction = max(0, min(1, ((point[0] - first[0]) * delta_x + (point[1] - first[1]) * delta_y) / length)) if length else 0
        distance = (point[0] - first[0] - fraction * delta_x) ** 2 + (point[1] - first[1] - fraction * delta_y) ** 2
        if distance > maximum:
            maximum, selected = distance, index
    if maximum > tolerance * tolerance:
        return simplify(points[:selected + 1], tolerance)[:-1] + simplify(points[selected:], tolerance)
    return [first, last]


def ring_points(ring):
    points = []
    for longitude, latitude in ring:
        if points:
            while longitude - points[-1][0] > 180:
                longitude -= 360
            while longitude - points[-1][0] < -180:
                longitude += 360
        points.append((longitude, latitude))
    reduced = simplify(points)
    if len(reduced) < 4:
        reduced = points
    return [(round(longitude, 4), round(latitude, 4)) for longitude, latitude in reduced]


def inside(longitude, latitude, ring):
    contained = False
    previous = ring[-1]
    for current in ring:
        if (current[1] > latitude) != (previous[1] > latitude):
            crossing = (previous[0] - current[0]) * (latitude - current[1]) / (previous[1] - current[1]) + current[0]
            if longitude < crossing:
                contained = not contained
        previous = current
    return contained


def contains(longitude, latitude, polygon):
    _, west, south, east, north, rings = polygon
    longitude += 360 * round(((west + east) / 2 - longitude) / 360)
    return west <= longitude <= east and south <= latitude <= north and inside(longitude, latitude, rings[0]) and not any(inside(longitude, latitude, hole) for hole in rings[1:])


def project(longitude, latitude, rotation):
    longitude, latitude, tilt = radians(longitude - rotation), radians(latitude), radians(12)
    horizontal = cos(latitude) * sin(longitude)
    vertical = sin(latitude) * cos(tilt) - cos(latitude) * cos(longitude) * sin(tilt)
    depth = sin(latitude) * sin(tilt) + cos(latitude) * cos(longitude) * cos(tilt)
    return 200 + horizontal * 151, 200 - vertical * 151, depth


def grid_line(points, rotation):
    segments, visible = [], False
    for longitude, latitude in points:
        horizontal, vertical, depth = project(longitude, latitude, rotation)
        if depth >= 0:
            segments.append(f"{'L' if visible else 'M'}{horizontal:.1f},{vertical:.1f}")
            visible = True
        else:
            visible = False
    return " ".join(segments)


def frame(rotation, land, polygons):
    pieces = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="400" viewBox="0 0 400 400">',
        '<defs><radialGradient id="sea" cx="36%" cy="28%"><stop stop-color="#16465c" stop-opacity=".75"/><stop offset=".7" stop-color="#0b263c" stop-opacity=".5"/><stop offset="1" stop-color="#020e1b" stop-opacity=".6"/></radialGradient><radialGradient id="halo"><stop offset=".87" stop-color="#67ece9" stop-opacity="0"/><stop offset=".91" stop-color="#67ece9" stop-opacity=".2"/><stop offset="1" stop-color="#67ece9" stop-opacity="0"/></radialGradient></defs>',
        '<circle cx="200" cy="200" r="170" fill="url(#halo)"/><circle cx="200" cy="200" r="151" fill="url(#sea)" stroke="#63cfcf" stroke-opacity=".65" stroke-width="1.2"/>',
    ]
    for latitude in range(-60, 61, 30):
        path = grid_line([(longitude, latitude) for longitude in range(-180, 181, 4)], rotation)
        pieces.append(f'<path d="{path}" fill="none" stroke="#6ae5dc" stroke-opacity=".16" stroke-width=".7"/>')
    for longitude in range(-180, 180, 30):
        path = grid_line([(longitude, latitude) for latitude in range(-90, 91, 4)], rotation)
        pieces.append(f'<path d="{path}" fill="none" stroke="#6ae5dc" stroke-opacity=".16" stroke-width=".7"/>')
    for longitude, latitude in land:
        horizontal, vertical, depth = project(longitude, latitude, rotation)
        if depth > 0:
            pieces.append(f'<circle cx="{horizontal:.1f}" cy="{vertical:.1f}" r="{.85 + depth * .55:.2f}" fill="#8eefe1" opacity="{.3 + depth * .6:.2f}"/>')
    paths = [grid_line(ring, rotation) for polygon in polygons for ring in polygon[5]]
    pieces.append(f'<path d="{" ".join(paths)}" fill="none" stroke="#9cece2" stroke-opacity=".58" stroke-width=".65" stroke-linejoin="round"/>')
    pieces.extend([
        '<ellipse cx="200" cy="200" rx="184" ry="62" transform="rotate(-24 200 200)" fill="none" stroke="#65d7e4" stroke-opacity=".35" stroke-width=".8"/>',
        '<ellipse cx="200" cy="200" rx="179" ry="79" transform="rotate(35 200 200)" fill="none" stroke="#78b4e4" stroke-opacity=".3" stroke-width=".8"/>',
        '<circle cx="200" cy="200" r="161" fill="none" stroke="#8ce9e3" stroke-opacity=".25" stroke-dasharray="2 8" stroke-width="1"/>',
        '</svg>',
    ])
    return "\n".join(pieces)


def main():
    source = json.loads(gzip.decompress((ASSETS / "natural-earth-map-units.geojson.gz").read_bytes()))
    catalog = json.loads((ASSETS / "countries.json").read_text())
    countries = {item["code"]: dict(item) for item in catalog}
    polygons = []
    for feature in source["features"]:
        properties, geometry = feature["properties"], feature["geometry"]
        code = properties["ISO_A2_EH"]
        if code in countries and "latitude" not in countries[code]:
            countries[code].update(latitude=properties["LABEL_Y"], longitude=properties["LABEL_X"])
        shapes = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        for shape in shapes:
            rings = [ring_points(ring) for ring in shape]
            longitudes, latitudes = zip(*rings[0])
            polygons.append((code if code in countries else "", min(longitudes), min(latitudes), max(longitudes), max(latitudes), rings))
    quoted = lambda value: json.dumps(value, ensure_ascii=False)
    lines = ["return {", "  countries = {"]
    for country in sorted(countries.values(), key=lambda item: item["name"].casefold()):
        lines.append("    {" + ", ".join([quoted(country["code"]), quoted(country["name"]), str(country.get("latitude", "nil")), str(country.get("longitude", "nil"))]) + "},")
    lines.extend(["  },", "}"])
    (ROOT / "geography_data.luau").write_text("\n".join(lines) + "\n", encoding="utf-8")
    latitude_bands = {band: [] for band in range(180)}
    for code, west, south, east, north, rings in polygons:
        bands = {}
        for ring in rings:
            previous = ring[-1]
            for current in ring:
                if previous[1] != current[1]:
                    first_band = max(0, min(179, floor(min(previous[1], current[1]) + 90)))
                    last_band = max(0, min(179, floor(max(previous[1], current[1]) + 90)))
                    for band in range(first_band, last_band + 1):
                        bands.setdefault(band, []).extend((*previous, *current))
                previous = current
        for band, edges in bands.items():
            latitude_bands[band].append((code, west, south, east, north, edges))
    destination = ROOT / "geography_bands"
    destination.mkdir(exist_ok=True)
    for band, shapes in latitude_bands.items():
        lines = ["return {", "  polygons = {"]
        cells = {}
        for polygon_index, (code, west, south, east, north, edges) in enumerate(shapes, 1):
            encoded = quoted(",".join(str(value) for value in edges))
            lines.append("    {" + ", ".join([quoted(code), str(west), str(south), str(east), str(north), encoded]) + "},")
            for column in range(72):
                cell_west = column * 5 - 180
                if any(cell_west + 5 >= west + shift and cell_west <= east + shift for shift in (-360, 0, 360)):
                    cells.setdefault(column, []).append(polygon_index)
        lines.extend(["  },", "  cells = {"])
        for cell, indices in sorted(cells.items()):
            lines.append(f"    [{cell}] = {{" + ",".join(str(index) for index in indices) + "},")
        lines.extend(["  },", "}"])
        (destination / f"band-{band:03d}.luau").write_text("\n".join(lines) + "\n", encoding="utf-8")
    land = [(longitude, latitude) for latitude in range(-84, 85, 3) for longitude in range(-178, 180, 3) if any(contains(longitude, latitude, polygon) for polygon in polygons)]
    for index in range(48):
        (ASSETS / f"frame-{index:02d}.svg").write_text(frame(index * 7.5, land, polygons), encoding="utf-8")
    print(f"Generated {len(countries)} picker entries, {len(polygons)} polygons and 48 frames.")


if __name__ == "__main__":
    main()

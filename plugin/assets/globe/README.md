# Offline globe geography

The rotating globe and its hit regions use the same simplified Natural Earth
1:50m Admin 0 map-unit geometry (5.1.1). Natural Earth data is public domain.
Map units distinguish overseas territories where a separate ISO code exists.
Boundaries are generalized and follow Natural Earth's de facto conventions;
the visualization is not a statement about disputed borders.

- Source: https://github.com/nvkelso/natural-earth-vector/blob/master/geojson/ne_50m_admin_0_map_units.geojson
- Dataset: https://www.naturalearthdata.com/downloads/50m-cultural-vectors/50m-admin-0-countries-2/
- Terms: https://www.naturalearthdata.com/about/terms-of-use/

`natural-earth-map-units.geojson.gz` retains the downloaded source for offline
reproduction. `countries.json` contains the ISO 3166-1 country/territory names
from the system iso-codes catalog plus Kosovo (XK). The picker includes entries
whose small islands are absent from this map scale. Empty ocean does not select
the nearest country. Radio station availability depends on the directory.

Run `python3 generate_globe.py` from the plugin directory to regenerate the
48 SVG frames and `geography_data.luau`. Geometry is simplified by at most
0.035 degrees in the source coordinate plane, then rounded to four decimals.
The generated hit data includes a five-degree longitude index and separate
one-degree latitude modules. A pointer callback loads only its small latitude
module and decodes the short candidate edge bands, never the complete world
map. Bouvet Island, Gibraltar, and United States Minor
Outlying Islands are picker-only at this map scale.

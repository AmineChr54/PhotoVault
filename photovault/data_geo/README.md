# Places and map outlines

Photo Vault finds place names and draws its map without internet, so the position of a photo never leaves the PC.
Everything it needs is in two files made by `tools/make_geo.py`.

| File | Contents | From | Licence |
|---|---|---|---|
| `cities.tsv.gz` | about 62,000 towns with more than 5,000 people: name, region, country, position, people | GeoNames; English names of about 150 big cities from Natural Earth | CC BY 4.0 |
| `outline.json.gz` | land, borders and lakes, names of countries, names of towns with 30,000 people or more | Natural Earth 1:50m; town and country names from GeoNames | public domain; the names CC BY 4.0 |

## Attribution

- City data © [GeoNames](https://www.geonames.org/), licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Changed: fewer columns, rounded positions, some English
  names, parts of bigger cities left out.
- Made with [Natural Earth](https://www.naturalearthdata.com/), public domain.

The map shows a short credit in its corner. Keep it, or show the attribution somewhere else in the app.
Borders and country names are as these sources have them and are no statement about disputed areas.

## Making them again

Download into one empty folder:

- <https://download.geonames.org/export/dump/> `cities5000.zip`, `admin1CodesASCII.txt`, `countryInfo.txt`
- <https://naciscdn.org/naturalearth/50m/cultural/ne_50m_admin_0_countries.zip>
- <https://naciscdn.org/naturalearth/50m/physical/ne_50m_lakes.zip>
- <https://naciscdn.org/naturalearth/10m/cultural/ne_10m_populated_places.zip>

Then run `python tools/make_geo.py <folder>` and raise `NAMES_VERSION` in `photovault/core/places.py`, so photos that
already have a place name get the new one.

The files here were made from the GeoNames files of 2026-12-31 and Natural Earth 5.0 (lakes) and 5.1 (the rest).

## Format

- `cities.tsv.gz`: a line with two columns (region, country) starts a group. The lines after it are towns in it: name,
  latitude × 1000, longitude × 1000, people in thousands (at least 1).
- `outline.json.gz`: `scale` (points per degree), `land` and `lakes` (rings `[x, y, dx, dy, ...]`, each point relative to the
  one before; holes run the other way round), `countries` (`[name, lat, lon, zoom from which to show it]`), `cities`
  (`[name, lat, lon]`, biggest first).

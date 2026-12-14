# City Scroller

![Amsterdam in City Scroller](docs/screenshot.png)

A screensaver that slowly pans across isometric pixel-art renderings of real cities.
The maps come from OpenStreetMap: roads, rail, water, parks, and every building,
with real heights where OSM has them.

Each city is lit for its real time of day: the sun's position is worked out from the
city's latitude/longitude and the current date and time, so you get daylight, a golden
dusk, or night with lit windows, street lamps and car headlights.
The season follows the date too (flipped for the southern hemisphere): blossom in spring,
autumn colours, bare trees in winter, and snow in cities where winters are snowy.
Birds and gulls cross the sky by day and steam rises from rooftops in winter.
The weather is the city's real current weather (clear, overcast, fog, drizzle, rain, snow,
thunderstorms) from [Open-Meteo](https://open-meteo.com/) (free, no key; only the city's
coordinates are sent, and results are cached for 30 minutes). Offline, it falls back to
occasional random weather.

## Files
- `fetch_cities.py`: downloads OSM data (Overpass API) for each city in `cities.txt` and
  bakes it into a 128x128 tile grid (20 m per tile, about 2.5 km square).
  Data goes to `~/.local/share/city-scroller/cities/`, raw OSM to `~/.cache/city-scroller/osm/`.
- `cityscroller.py`: the renderer and screensaver. Rendered maps are cached as PNGs in `~/.cache/city-scroller/`.
- `install-system.sh`: registers it with xfce4-screensaver (run with sudo). xfce4-screensaver only
  launches programs in `/usr/libexec/xscreensaver/`, so this symlinks the script there and adds
  `/usr/local/share/applications/screensavers/city-scroller.desktop`.

## Usage
Needs Python 3 with pygame, numpy and Pillow.
```
./fetch_cities.py                          # fetch cities in cities.txt that aren't downloaded yet
./fetch_cities.py "Portland" 45.5190 -122.6780   # add one city by name + centre lat/lon
./fetch_cities.py --rebake                 # re-process cached OSM data after changing fetch_cities.py
./cityscroller.py                          # windowed preview (N / Space = next city, Esc = quit)
./cityscroller.py --fullscreen --scale=3   # chunkier pixels
./cityscroller.py --prerender              # pre-render all cities (avoids a ~1 s pause on first show)
./cityscroller.py --snapshot out.png Amsterdam --sun=-12 --season=autumn --weather=rain
                                           # one frame to a PNG; --sun / --season / --weather force them
```
Then pick "City Scroller" in xfce4-screensaver-preferences, or:
```
xfconf-query -c xfce4-screensaver -p /saver/themes/list -t string -s screensavers-city-scroller -a
```

Map data © OpenStreetMap contributors (ODbL).

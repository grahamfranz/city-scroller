# City Scroller

![Amsterdam in City Scroller](docs/screenshot.png)

A screensaver that slowly pans across isometric pixel-art renderings of real cities.
The maps come from OpenStreetMap: roads, rail, water, parks, and every building,
with real heights where OSM has them.

## Files
- `fetch_cities.py`: downloads OSM data (Overpass API) for each city in `cities.txt` and
  bakes it into a 128x128 tile grid (20 m per tile, about 2.5 km square).
  Data goes to `~/.local/share/city-scroller/cities/`, raw OSM to `~/.cache/city-scroller/osm/`.
- `cityscroller.py`: the renderer and screensaver. Rendered maps are cached as PNGs in `~/.cache/city-scroller/`.
- `~/.local/share/applications/screensavers/city-scroller.desktop`: registers it with xfce4-screensaver.

## Usage
```
./fetch_cities.py                          # fetch cities in cities.txt that aren't downloaded yet
./fetch_cities.py "Portland" 45.5190 -122.6780   # add one city by name + centre lat/lon
./fetch_cities.py --rebake                 # re-process cached OSM data after changing fetch_cities.py
./cityscroller.py                          # windowed preview (N / Space = next city, Esc = quit)
./cityscroller.py --fullscreen --scale=3   # chunkier pixels
./cityscroller.py --prerender              # pre-render all cities (avoids a ~1 s pause on first show)
```
Switch screensavers in xfce4-screensaver-preferences, or:
```
xfconf-query -c xfce4-screensaver -p /saver/themes/list -t string -s screensavers-city-scroller -a
xfconf-query -c xfce4-screensaver -p /saver/themes/list -t string -s screensavers-xscreensaver-mapscroller -a   # back to Map Scroller
```

Map data © OpenStreetMap contributors (ODbL).

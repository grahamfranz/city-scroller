# City Scroller

![Amsterdam in City Scroller](docs/screenshot.png)

A screensaver that slowly pans across isometric pixel-art renderings of real cities.
The maps come from OpenStreetMap: roads, rail, water, parks, and every building,
with real heights, and real facade and roof colours, where OSM has them.
Road markings follow the local rules (yellow centre lines in the Americas, one-way
streets marked as such), pedestrian streets are paved walkways without cars, and roads
and railways that go underground end at a tunnel mouth: cars and trains drive in and
come out of another one. Railway lines that end above ground get buffer stops.
Ferries follow their real routes, and boats, cars and trains move along the real network.
Coasts, river banks and ponds follow OSM's outline at 5 m resolution (traced in straight
and 45-degree pixel steps), while streets, buildings and quays keep the tile grid.
Beaches get shallows, wet sand and surf rolling in, with umbrellas and towels in season.
Buildings with no mapped height take after their nearest mapped neighbours, so a
district keeps its character (Copacabana's towers, Venice's low palazzi) anywhere.
Roads that cross over other roads or railways rise on overpasses, with ramps either side.
Farmland gets crop rows that change with the season; large areas the map leaves blank
become fields too where there is mapped farmland nearby, or rough meadow elsewhere.
Orchards, vineyards and rice are drawn as such where tagged (rice is also assumed for
unlabelled farmland in wet, warm monsoon Asia). Five years of climate records decide
which places are desert or parched, and the ground turns white when there is really snow
lying there now (or, offline, when the month is normally freezing).
Palms grow where winters are warm: mostly in hot deserts and along tropical beaches.

Cattle graze on mapped pasture and meadow in farm country, and on some of the unlabelled
fields. Parking lots fill according to the buildings around them and the local hour;
umbrellas come out on beaches near built-up places when it is warm, dry and daytime there.
Road traffic follows the size of the road, how built-up its surroundings are and the hour.
These are estimates: nothing live says how full a real lot, road or beach is.

Private places: list them in `~/.config/city-scroller/cities.txt` (same format as
`cities.txt`) and run `./fetch_cities.py`. That file and the map data stay outside the repo.
Coordinates do go to OpenStreetMap's Overpass server (exact) and to Open-Meteo (rounded to
about 1 km for weather, 10 km for climate).
Tracks that are only covered (by a road, deck or station) stay at ground level and run
straight through underneath.

Each city is lit for its real time of day: the sun's position is worked out from the
city's latitude/longitude and the current date and time, so you get daylight, a golden
dusk, or night with lit windows, street lamps and car headlights.
The season follows the date too (flipped for the southern hemisphere): blossom in spring,
autumn colours, bare trees in winter, and snow in cities where winters are snowy.
Birds and gulls cross the sky by day; in spring and autumn, V-formations migrate
poleward or toward the equator. In winter, steam rises from rooftop stacks.
The weather is the city's real current weather (clear, overcast, fog, drizzle, rain, snow,
thunderstorms) from [Open-Meteo](https://open-meteo.com/) (free, no key; only the city's
coordinates are sent, and results are cached for 30 minutes). Offline, it falls back to
occasional random weather.

Now and then something drifts through the sky: a hot-air balloon or a blimp by day,
and at night the blimp, or very occasionally a UFO that stops to beam something up.
There are fireworks at local midnight on New Year's (local time comes from Open-Meteo's
time zone, with a longitude guess offline), on the 4th of July in US cities and on
Bastille Day in France.

Small details fill in where the map supports them: air-conditioning units and solar panels
on flat roofs, neon signs on busy commercial streets (glowing at night, more of them in
dense districts), swimming-area buoys off beaches and channel markers along ferry routes,
and a sprinkling of people in plazas, parks and on beaches (fewer at night, in bad
weather and in winter), with swimmers on summer days.

For a quieter screen, the calm setting turns off people, birds and sky visitors:
create `~/.config/city-scroller/settings.json` containing `{"calm": true}`
(or pass `--calm`).

On battery power the frame rate drops from 30 to 20 fps.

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
./fetch_cities.py --add-rail-tunnels       # add railway tunnels to raw data fetched by older versions
./fetch_cities.py --add-climate            # add climate records to cities fetched by older versions, then --rebake
./fetch_cities.py --check                  # per-city sanity numbers (buildings, coverage, tunnels...)
./cityscroller.py                          # windowed preview (N / Space = next city, Esc = quit)
./cityscroller.py --fullscreen --scale=3   # chunkier pixels
./cityscroller.py --prerender              # pre-render all cities (avoids a ~1 s pause on first show)
./cityscroller.py --snapshot out.png Amsterdam --sun=-12 --season=autumn --weather=rain
                                           # one frame to a PNG; --sun / --season / --weather force them
                                           # (--visitor=balloon|blimp|ufo|fireworks too)
```
Every bake compares each city with its previous bake and prints a `CHECK` line when a
number swings by more than 15% (say, building coverage dropping from 65% to 23%), so a
baking bug shows up before it reaches the screen. The baseline lives in
`~/.local/share/city-scroller/metrics.json`.

Then pick "City Scroller" in xfce4-screensaver-preferences, or:
```
xfconf-query -c xfce4-screensaver -p /saver/themes/list -t string -s screensavers-city-scroller -a
```

Map data © OpenStreetMap contributors (ODbL).

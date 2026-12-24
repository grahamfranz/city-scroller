# City Scroller

![Saint-Émilion in City Scroller](docs/screenshot.png)

A screensaver that drifts over pixel-art maps of real cities, drawn from OpenStreetMap
and lit for the actual time, season and weather in each place.

- **Real maps.** Streets, railways, water, parks and every mapped building, with real
  heights and colors where OpenStreetMap has them.
- **Right now, over there.** Daylight and dusk follow the sun, and rain, fog and snow
  follow the current weather.
- **Things going on.** Traffic, trains, ferries and boats, grazing cattle, fountains, busy
  beaches, birds, and now and then a hot-air balloon.
- **Lively nights.** Street lamps, headlights, floodlit landmarks and reflections in the
  water, with fewer lit windows as it gets late.
- **Anywhere you like.** Add any place by name and coordinates.

## Getting started

Needs Python 3.11 or newer with pygame (or pygame-ce), numpy and Pillow. The screensaver
runs with the system's `python3`, so install them there, not only in a virtual environment:

```sh
sudo dnf install python3-pygame python3-numpy python3-pillow     # Fedora
sudo apt install python3-pygame python3-numpy python3-pil        # Debian, Ubuntu
pip install --user pygame-ce numpy Pillow                        # elsewhere
```

(Use pygame-ce with pip on the newest Python releases: plain pygame may have no build for them yet.)

```sh
./fetch_cities.py            # download the cities in cities.txt (takes a while)
./cityscroller.py            # preview in a window (N = next city, Esc = quit)
sudo ./install-system.sh     # make it available to xfce4-screensaver
```

Then choose "City Scroller" in the XFCE screensaver settings. The installer links to this
folder, so leave it where it is. The map server is often busy: fetching retries on its own.

### Plain xscreensaver

The installer puts the program where xscreensaver looks for hacks, so the same install
works there too (only tested with XFCE). Add this line to the `programs:` list in
`~/.xscreensaver` and pick "City Scroller" in `xscreensaver-settings`:

```
  "City Scroller"   /usr/libexec/xscreensaver/city-scroller   \n\
```

## Adding places

```sh
./fetch_cities.py "Portland" 45.5190 -122.6780
```

Each map covers about 2.5 km around the point you give. To keep a list, add lines to
`cities.txt`, or to `~/.config/city-scroller/cities.txt` for places you'd rather not
commit, and run `./fetch_cities.py`.

Fetching only downloads map data: one file per place in `~/.local/share/city-scroller/cities/`
(the raw downloads are kept in `~/.cache/city-scroller/osm/`). The screensaver draws each map
the first time it shows it and keeps the picture in `~/.cache/city-scroller/`. To see one
yourself, run `./cityscroller.py --snapshot portland.png Portland`; add `--full` to also save
the whole map.

How full a map looks depends on OpenStreetMap: in some towns and suburbs few buildings have
been mapped yet, and the map will show roads with little between them.

## Settings

The screensaver reads `~/.config/city-scroller/settings.json`, if it exists:

```json
{"calm": true, "scale": 3}
```

| Setting | Effect |
|---|---|
| `"calm": true` | Just the city, slowly: no people, birds, aircraft, sirens or fireflies, nothing flashing, half the traffic, few boats, softer rain and neon |
| `"scale": 3` | Pixel size, 1 to 4 (default 2). Bigger means chunkier pixels and less of the map on screen |

Changes apply the next time the screensaver starts. The small preview in the settings
dialog always uses scale 1.

## Running it by hand

`./cityscroller.py` also takes these options in a terminal:

| Option | Effect |
|---|---|
| `--fullscreen` | Fill the screen instead of a window |
| `--calm`, `--scale=3` | Same as the settings above, for this run only |
| `--prerender` | Draw every map ahead of time, so none take a few seconds to appear later |
| `--snapshot out.png Amsterdam` | Save one frame; add `--sun=-12`, `--hour=8`, `--season=autumn` or `--weather=rain` to set the scene |

## What's real and what's guessed

The map, daylight, weather and snow cover are real. Traffic, parked cars, beach crowds and
cattle are estimates based on the surroundings, the climate and the local time. Missing
building heights are filled in from the buildings around them, and housing areas that have
streets on the map but no buildings yet get made-up homes.

## Known limits

- Places where OpenStreetMap has streets but few buildings get made-up homes along the
  streets, so they look lived in but won't match the real houses.
- Every road and building sits on flat ground: there are no hills.
- The first time each place is shown it takes a few seconds to draw; `--prerender` does
  this ahead of time.
- Tested with the XFCE screensaver on Linux only.

## Privacy

Fetching a place sends its coordinates to OpenStreetMap's Overpass server, and rounded ones
to [Open-Meteo](https://open-meteo.com/) for climate. While running, it asks Open-Meteo for
the weather, to within about 1 km. Offline, it makes the weather up.

## Credits

Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL).
Weather and climate data by [Open-Meteo](https://open-meteo.com/) (CC BY 4.0).

## License

The code is under the [MIT License](LICENSE). Map data fetched from OpenStreetMap stays under
the ODbL, and the screenshot shows OpenStreetMap data, so the credit above applies to it.

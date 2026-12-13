# Overflight data (CREATE48 site map)

Written every hour by the "Overflight logger" GitHub Action (.github/workflows/flight-log.yml on main).

- `runs/*.json`: one file per ~54-minute logging run: polls, sources, and each aircraft pass within 1 mi of a site-map property below 10,000 ft (time, ICAO hex, callsign, type, property id, closest straight-line distance in miles, altitude in ft at closest point, ground speed).
- `overfly.json`: rolling 28-day summary per property, scaled to flights per day: `h05` within 0.5 mi below 3,000 ft; `l05` within 0.5 mi below 1,500 ft; `h1` within 1 mi below 3,000 ft; `a1` within 1 mi below 10,000 ft; `max` busiest full day; `peak` busiest hour (Pacific); `ops` top operators by callsign prefix.

Source: public ADS-B data from adsb.lol (ODbL), airplanes.live as fallback, from volunteer receivers. Aircraft without ADS-B and coverage gaps are missed, so counts are minimums. Screening data, not a noise measurement.

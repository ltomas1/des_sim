# Hot Water Tank — Configuration Guide

## Overview

The hot water tank model and its Mosaik simulator come from the external
`mosaik-heatpump` package (pinned at 1.0.1), in
`mosaik_components.heatpump.hotwatertank`. The tank itself is documented there:

- [Hot water tank model](https://mosaik.readthedocs.io/en/3.4.0/ecosystem/components/mosaik-heatpump/models/hotwatertank.html)

The `tank` block of the input file is passed to that model unchanged, so all of its
parameters — `height`, `volume`, `T_env`, `htc_walls`, `htc_layers`, `n_layers`,
`n_sensors`, `connections`, `heating_rods` — keep their upstream meaning and are
documented upstream.

des_sim wraps that simulator in
[`src/des_sim/models/hotwatertank_mosaik.py`](../src/des_sim/models/hotwatertank_mosaik.py)
and adds one parameter, described below.

## Parameters

### Optional

Set per connection, inside `tank.connections`, alongside that connection's `pos`.

| Parameter | Type | Unit | Default | Description |
|---|---|---|---|---|
| `force_position` | bool | — | `true` | Layer selection for an inflow (`F > 0`). `true`: the inflow enters the layer at the connection's `pos`. `false`: upstream behaviour — the inflow enters the layer whose temperature is closest to the inflow temperature, and `pos` is ignored. |

> Outflows (`F <= 0`) always use the layer at `pos` and are unaffected by this parameter.

> The default differs from upstream, where inflows are always placed by temperature. A connection that needs the upstream behaviour has to set `"force_position": false` explicitly.


## Sample parameters

```json
"tank": {
  "height": 2500,
  "volume": 20000,
  "T_env": 20.0,
  "htc_walls": 0.28,
  "htc_layers": 0.897,
  "n_layers": 3,
  "n_sensors": 3,
  "connections": {
    "hp_in":    { "pos": 2200 },
    "hp_out":   { "pos": 100 },
    "heat_in":  { "pos": 150, "force_position": false },
    "heat_out": { "pos": 2350 }
  }
}
```

Here `hp_in` injects into the layer at 2200 mm, and `heat_in` is placed by temperature
as upstream would place it.

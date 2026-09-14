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
and adds two parameters, described below.

## Parameters

### Optional — per connection

Set inside `tank.connections`, alongside that connection's `pos`.

| Parameter | Type | Unit | Default | Description |
|---|---|---|---|---|
| `force_position` | bool | — | `true` | Layer selection for an inflow (`F > 0`). `true`: the inflow enters the layer at the connection's `pos`. `false`: upstream behaviour — the inflow enters the layer whose temperature is closest to the inflow temperature, and `pos` is ignored. |

> Outflows (`F <= 0`) always use the layer at `pos` and are unaffected by this parameter.

> The default differs from upstream, where inflows are always placed by temperature. A connection that needs the upstream behaviour has to set `"force_position": false` explicitly.

### Optional — per tank

Set in the `tank` block itself, alongside `n_layers`.

| Parameter | Type | Unit | Default | Description |
|---|---|---|---|---|
| `merge_layers` | bool | — | `true` | What the tank does when a step would move more water through a layer than the layer holds. `true`: the tank re-grids onto fewer, larger layers for as long as the flow demands it. `false`: upstream behaviour — the step is subdivided instead and `n_layers` is fixed. |

> Upstream subdivides the step because past one layer volume the layer is fully displaced partway through, while its outflow is still charged at the temperature it started with. Subdividing keeps the tank's interior correct, but the tank still publishes only one outlet temperature per step, so the error reappears at the Mosaik boundary instead of going away.

> `merge_layers` satisfies the same condition from the other side, leaving the step alone and enlarging the layers. It coarsens as little as it can — nine layers may only need to drop to three — and returns to `n_layers` as soon as the flow allows. A tank whose flow exceeds its **entire** volume in one step cannot be helped this way and still subdivides.

> Re-gridding conserves energy exactly; what it costs is stratification detail, and that cost does not show up in an energy balance. Treat a balanced run as necessary, not sufficient — to check the result itself, compare against the same configuration at a smaller `STEP_SIZE`.

> Between steps the tank may hold fewer than `n_layers` layers. Mosaik attributes are fixed at `create()` and per-layer temperatures are not exported, so the CSV output is unaffected, but code reading `layers` or `T_layers` directly sees the current grid.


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
  "merge_layers": true,
  "connections": {
    "hp_in":    { "pos": 2200 },
    "hp_out":   { "pos": 100 },
    "heat_in":  { "pos": 150, "force_position": false },
    "heat_out": { "pos": 2350 }
  }
}
```

Here `hp_in` injects into the layer at 2200 mm, and `heat_in` is placed by temperature
as upstream would place it. The tank normally runs on its three configured layers, and
drops to two or one on the steps whose flow will not fit in a third of the vessel.

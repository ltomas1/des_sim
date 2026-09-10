"""Hot water tank: upstream's tank, plus a fixed injection layer.

The tank model itself is **not** des_sim's. Both the model
(`mosaik_components.heatpump.hotwatertank.hotwatertank.HotWaterTank`) and its mosaik
simulator come from the external `mosaik-heatpump` package, pinned at 1.0.1, and are
documented there -- layers, connections, sensors, heating rods, and the `tank` block of
`input_params.json`, which is passed to upstream's constructor unchanged. See
`docs/hotwatertank.md` for where to read that.

This module adds exactly one thing on top: `force_position`.

force_position patch for Connection.update()
--------------------------------------------
Upstream behaviour (see Connection's docstring in hotwatertank.py): for an INFLOW
connection (F > 0) the corresponding layer is picked dynamically by temperature matching
-- whichever layer's current temperature is closest to the connection's own temperature
-- regardless of `pos`. Only OUTFLOW connections (F <= 0) use the fixed, pos-derived
layer.

For the heat pump's inlet port that defeats the purpose of a "vary the injection layer"
sweep: that port is always an inflow (F = cond_m >= 0) while the HP is running, so its
actual target layer would always be whichever layer is thermally closest to the HP's
condenser outlet temperature -- almost always the hottest (usually top) layer -- no matter
what `pos` is configured to. Measured over 200-step runs, injection height makes exactly
0.00 K of difference to the delivered temperature without this patch.

The patch adds a `force_position` flag on Connection instances. When set, update() uses
the pos-derived layer (corresponding_layer_pos), exactly like the existing outflow
behaviour, even when F > 0.

It defaults to **True**, i.e. every connection honours its configured `pos` unless the
tank config says otherwise -- which is a deliberate departure from upstream. Turn it off
per connection, alongside `pos`:

    "connections": {"heat_in": {"pos": 150, "force_position": false}, ...}

`create()` reads that key and sets the flag; `Connection.__init__` itself only ever reads
`params['pos']` (hotwatertank.py:527) and ignores the extra key.
"""
from mosaik_components.heatpump.hotwatertank.hotwatertank import (
    MassFlow,
    Connection,
)
from mosaik_components.heatpump.hotwatertank.hotwatertank_mosaik import (
    HotWaterTankSimulator as _UpstreamSim,
)

_original_connection_update = Connection.update


def _connection_update_with_force_position(self, adapted_step_size_mode=False):
    # Inflows only. An outflow already uses the pos-derived layer upstream, and on the way
    # there it also fills _T_buffer while sub-stepping (hotwatertank.py:541-542); returning
    # early would skip that and silently change the temperature the port publishes. The
    # try/except mirrors upstream's own guard for F being None before the first step.
    try:
        forced = getattr(self, 'force_position', True) and self.F > 0
    except TypeError:
        forced = False
    if forced:
        self.corresponding_layer = self.corresponding_layer_pos
        return
    return _original_connection_update(self, adapted_step_size_mode)


Connection.update = _connection_update_with_force_position


class HotWaterTankSimulator(_UpstreamSim):
    """Upstream's tank simulator, with force_position passed through from the config.

    Everything else -- init(), step(), get_data(), the entities it builds -- is upstream's
    and unchanged.
    """

    def _compute_n_substeps(self, model, step_size):
        """
        Mirror the exact CFL check from HotWaterTank.step():
        1. Assign connection flows to their corresponding layers (as massflows)
        2. Check per-layer inflow/outflow against layer volume
        3. Compute the required number of sub-steps
        4. Clean up the temporary massflows again

        Diagnostic only -- nothing in the step path calls this. It answers "how many
        pieces did this step need", which is otherwise invisible because the warning at
        hotwatertank.py:297 is commented out, and it is the number that says whether
        STEP_SIZE is too coarse for the tank.
        """

        # Step 1: assign connection flows to layers (same as model.step())
        for key, connection in model.connections.items():
            try:
                if connection.F > 0:
                    if connection.T is not None:
                        connection.corresponding_layer.add_massflow(
                            MassFlow(connection.F, connection.T))
                else:
                    connection.corresponding_layer.add_massflow(
                        MassFlow(connection.F, connection.T))
            except TypeError:
                pass

        # Step 2: compute V_factors exactly as model.step() does
        V_factors = []
        for idx, layer in enumerate(model.layers):
            V_in = layer.inflow * step_size
            V_out = abs(layer.outflow * step_size)
            V = max(V_in, V_out)
            if V > layer.volume:
                V_factors.append(V // layer.volume + (V % layer.volume > 0))

        # Step 3: clean up temporary massflows
        for layer in model.layers:
            layer.empty_massflows()

        return int(max(V_factors)) if V_factors else 1

    def create(self, num, model, params=None, init_vals=None, snapshot=None):
        entities = super().create(num, model, params, init_vals, snapshot)
        # Pass force_position through from the tank config. The flag defaults to True in
        # _connection_update_with_force_position, so this has to set False as well as
        # True -- otherwise a connection could never opt out.
        for entity in entities:
            connections = self.models[entity['eid']].connections
            for name, conn_params in (params or {}).get('connections', {}).items():
                if 'force_position' in conn_params:
                    conn = connections.get(name)
                    if conn is not None:
                        conn.force_position = bool(conn_params['force_position'])
        return entities

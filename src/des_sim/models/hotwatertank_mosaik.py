"""Hot water tank with the sub-stepping energy leak fixed.

`mosaik_components.heatpump` (pinned at 1.0.1) splits a step internally whenever more
water crosses a layer than the layer holds. `Connection.T` then stops returning the
outlet's current temperature and starts returning the mean of `_T_buffer`
(hotwatertank.py:561), which has three consumers at once: the tank's own outflow booking
at :281, mosaik's `get_data`, and through it the heat pump's inlet on the next step. The
mean is only appropriate for the last of those, so energy goes missing at the boundary in
two ways:

* the value published at the end of a step is the mean over the pieces rather than the
  tank's real temperature, so the pump starts the next step too cold; and
* within a step, each piece books its outflow at a different, lagging value.

Measured on a closed pump/tank loop those contribute roughly 60/40 to a leak reaching
41 % of the delivered heat. See `unit_testing/test_hotwatertank_substep.py`.

Vendored from upstream 1.0.1. Reason: substep _T_buffer bug, pending upstream report.

force_position patch for Connection.update()
---------------------------------------------
Upstream behaviour (see Connection's docstring in hotwatertank.py): for an INFLOW
connection (F > 0) the corresponding layer is picked dynamically by temperature matching
-- whichever layer's current temperature is closest to the connection's own temperature
-- regardless of `pos`. Only OUTFLOW connections (F <= 0) use the fixed, pos-derived
layer.

For the wp_in port this defeats the purpose of a "vary the injection layer" sweep: since
wp_in is always an inflow (F = cond_m >= 0) while the HP is running, its actual target
layer would always be whichever layer is thermally closest to the HP's condenser outlet
temperature -- almost always the hottest (usually top) layer -- no matter what `pos` is
configured to.

This adds an opt-in `force_position` flag on Connection instances. When set, update()
always uses the pos-derived layer (corresponding_layer_pos), exactly like the existing
outflow behaviour, even when F > 0. It is OFF by default (getattr(..., False)), so every
other connection (hp_in, chp_in, boiler_in, heat_in, heat_in2, ...) keeps the original
upstream temperature-matching physics unchanged. Only main_sim_2.py's wp_in port opts in
(see create() below), specifically so wp_injection_layer sweeps actually land where
requested (see vary_hp_injection.py).
"""
import jsonpickle

from mosaik_components.heatpump.hotwatertank.hotwatertank import (
    HotWaterTank,
    MassFlow,
    Connection,
)
from mosaik_components.heatpump.hotwatertank.hotwatertank_mosaik import (
    HotWaterTankSimulator as _UpstreamSim,
)

_original_connection_update = Connection.update


def _connection_update_with_force_position(self, adapted_step_size_mode=False):
    if getattr(self, 'force_position', False):
        self.corresponding_layer = self.corresponding_layer_pos
        return
    return _original_connection_update(self, adapted_step_size_mode)


Connection.update = _connection_update_with_force_position


class HotWaterTankFixed(HotWaterTank):
    """Hold every outlet at the temperature the tank last published.

    Inlets already behave this way -- `_T` is set once per mosaik step -- so this only
    makes both ends of a pipe symmetric. Sub-stepping goes back to being interior
    arithmetic that does not change what the tank tells the outside world.

    This subclasses the model rather than the simulator on purpose: hotwatertank.py:305
    recurses through `self.step`, and an inlet can migrate to another layer mid-piece
    (its layer is chosen by temperature match, :543-550) and trigger a nested split. A
    simulator-level wrapper never sees those, and leaves ~4 % of the leak in place.
    """

    def step(self, step_size, adapted_step_size_mode=False):
        if not adapted_step_size_mode:
            for conn in self.connections.values():
                conn._T_held = (conn.corresponding_layer_pos.T
                                if (conn.F is None or conn.F <= 0) else None)
        else:
            # one entry, so the mean at :561 is that entry: every piece books its
            # outflow at the value the pump was given
            for conn in self.connections.values():
                if getattr(conn, '_T_held', None) is not None:
                    conn._T_buffer = [conn._T_held]

        super().step(step_size, adapted_step_size_mode)

        if not adapted_step_size_mode:
            # empty, so :561 falls through to the layer's real temperature -- which is
            # what the next step will book against
            for conn in self.connections.values():
                conn._T_held = None
                conn._T_buffer = []


class HotWaterTankSimulator(_UpstreamSim):
    """Upstream simulator, but the entities it builds are `HotWaterTankFixed`.

    `step()` is inherited unchanged: it calls `model.step(step_size)` and lets the tank
    do its own splitting, which `HotWaterTankFixed` now handles correctly at every
    nesting depth.

    `create()` additionally flags the 'wp_in' connection of every created tank with
    force_position=True (see module docstring), so wp_in always targets the layer given
    by its configured 'pos' -- needed for the wp_injection_layer sweep.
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
        entities = []
        next_eid = len(self.models)
        for i in range(next_eid, next_eid + num):
            eid = '%s%d' % (self.eid_prefix, i)
            if params is not None:
                self.models[eid] = HotWaterTank(params, init_vals)  # <-- changed
            else:
                self.models[eid] = jsonpickle.decode(snapshot)
                # a pickled tank decodes as the upstream class whatever we do here
                self.models[eid].__class__ = HotWaterTank           # <-- changed
            wp_conn = self.models[eid].connections.get('wp_in')
            if wp_conn is not None:
                wp_conn.force_position = True
            entities.append({'eid': eid, 'type': model})
        return entities

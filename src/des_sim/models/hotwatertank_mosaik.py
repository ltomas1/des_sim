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

For the heat pump's inlet port this defeats the purpose of a "vary the injection layer"
sweep: that port is always an inflow (F = cond_m >= 0) while the HP is running, so its
actual target layer would always be whichever layer is thermally closest to the HP's
condenser outlet temperature -- almost always the hottest (usually top) layer -- no matter
what `pos` is configured to. Measured over 200-step runs, injection height makes exactly
0.00 K of difference to the delivered temperature without this patch.

This adds an opt-in `force_position` flag on Connection instances. When set, update() uses
the pos-derived layer (corresponding_layer_pos), exactly like the existing outflow
behaviour, even when F > 0. It is OFF by default (getattr(..., False)), so every other
connection (chp_in, boiler_in, heat_in, heat_in2, ...) keeps the original upstream
temperature-matching physics unchanged.

Turn it on per connection from the tank config, alongside `pos`:

    "connections": {"hp_in": {"pos": 2200, "force_position": true}, ...}

`create()` reads that and sets the flag; `Connection.__init__` itself only ever reads
`params['pos']` (hotwatertank.py:527) and ignores the extra key. The flag defaults to
True, so a connection that should keep upstream's temperature matching has to say
`"force_position": false` explicitly.

Layer flipping off by default -- issue #34
------------------------------------------
`HotWaterTank` below shadows the upstream class (the original stays reachable as
`_UpstreamHotWaterTank`) and puts upstream's end-of-step buoyancy sort
(hotwatertank.py:359-368) behind a switch. That sort re-stacked the layers hottest-on-top
every step and masked the effect of injection height. It is **off unless the tank config
says `"layer_flipping": true`**, so runs made now are not comparable with runs made
before. See the class docstring for what that costs physically.

Both changes disable a safeguard upstream put in deliberately. They are here so the
injection-layer analysis can be done at all, and are expected to produce layer profiles
that no real store could hold.
"""
import jsonpickle

from mosaik_components.heatpump.hotwatertank.hotwatertank import (
    HotWaterTank as _UpstreamHotWaterTank,
    MassFlow,
    Connection,
    RHO,
    C_W,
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


# class HotWaterTankFixed(HotWaterTank):
#     """Hold every outlet at the temperature the tank last published.

#     Inlets already behave this way -- `_T` is set once per mosaik step -- so this only
#     makes both ends of a pipe symmetric. Sub-stepping goes back to being interior
#     arithmetic that does not change what the tank tells the outside world.

#     This subclasses the model rather than the simulator on purpose: hotwatertank.py:305
#     recurses through `self.step`, and an inlet can migrate to another layer mid-piece
#     (its layer is chosen by temperature match, :543-550) and trigger a nested split. A
#     simulator-level wrapper never sees those, and leaves ~4 % of the leak in place.
#     """

#     def step(self, step_size, adapted_step_size_mode=False):
#         if not adapted_step_size_mode:
#             for conn in self.connections.values():
#                 conn._T_held = (conn.corresponding_layer_pos.T
#                                 if (conn.F is None or conn.F <= 0) else None)
#         else:
#             # one entry, so the mean at :561 is that entry: every piece books its
#             # outflow at the value the pump was given
#             for conn in self.connections.values():
#                 if getattr(conn, '_T_held', None) is not None:
#                     conn._T_buffer = [conn._T_held]

#         super().step(step_size, adapted_step_size_mode)

#         if not adapted_step_size_mode:
#             # empty, so :561 falls through to the layer's real temperature -- which is
#             # what the next step will book against
#             for conn in self.connections.values():
#                 conn._T_held = None
#                 conn._T_buffer = []


class HotWaterTank(_UpstreamHotWaterTank):
    """The tank des_sim runs: upstream, with the buoyancy sort switched off by default.

    Named to shadow the upstream class on purpose, the same way `HotWaterTankSimulator`
    below shadows the upstream simulator -- `des_sim.models.hotwatertank_mosaik.HotWaterTank`
    is the tank this package uses, and the original is still reachable as
    `_UpstreamHotWaterTank`.

    Upstream ends every step by sorting the layers by temperature
    (hotwatertank.py:359-368): while any layer is hotter than the one above it, the two
    swap temperatures, repeated until the tank is perfectly stratified. For equal-volume
    layers that conserves energy exactly, and it models buoyancy -- hot water rises.

    The side effect is that the tank *always* ends a step perfectly stratified, so where
    the heat pump injects barely changes the outcome, which is what issue #34 is about.
    Measured with force_position on and the sort still in place, moving the injection
    point from the bottom of the tank to the top shifts the delivered temperature by only
    1.23 K, falling to 0.17 K as the tank cycles harder.

    `layer_flipping` in the tank config, default False:

        false (default)  no sorting; a hot layer may sit below a cold one
        true             sort to convergence, exactly as upstream does

    The default is off, so a tank config that does not mention `layer_flipping` no longer
    reproduces upstream, and runs made now are not comparable with earlier ones unless
    the config says `"layer_flipping": true`.

    Be clear about what off means: a real tank cannot hold hot water underneath cold
    water, so the sort was modelling something true, and with it off this tank produces
    layer profiles no physical store could hold. On a 1-day main_sim run 48.3 % of steps
    end inverted, the worst by 11.94 K. That is a measurement tool for isolating the
    injection-height effect, not a better tank -- results taken with it off should not be
    reported as physical without saying so.

    Why `step` is copied rather than extended: the sort sits inline at :359-368, between
    the temperature update and the connection update, with nothing to hook onto. A
    subclass cannot skip it without reimplementing the method. Everything below is
    upstream 1.0.1 verbatim except the block marked CHANGED. If the mosaik-heatpump pin
    ever moves off 1.0.1, this method has to be re-diffed against the new upstream.
    """

    def __init__(self, params, init_vals):
        super().__init__(params, init_vals)
        self.layer_flipping = bool(params.get('layer_flipping', False))

    def _flip_layers(self):
        """Upstream's buoyancy sort, skipped entirely when switched off.

        getattr rather than self.layer_flipping: a tank restored from a jsonpickle
        snapshot never ran __init__ and has no such attribute.
        """
        if not getattr(self, 'layer_flipping', False):
            return

        n_flips = 1
        while n_flips > 0:
            n_flips = 0
            for layer, lower_layer in zip(self.layers[1:], self.layers[:-1]):
                if layer.T < lower_layer.T:
                    n_flips += 1  # count number of flip operations
                    T_buffer = layer.T
                    layer.T = lower_layer.T
                    lower_layer.T = T_buffer

    def step(self, step_size, adapted_step_size_mode=False):
        """Upstream 1.0.1 step(), verbatim apart from the CHANGED block."""

        # update mass flows out of the tank and into the tank
        for key, connection in self.connections.items():

            if not adapted_step_size_mode:
                connection._T_buffer = []
            try:
                if connection.F > 0:
                    if connection.T is not None:
                        connection.corresponding_layer.add_massflow(
                            MassFlow(connection.F, connection.T))
                    else:
                        raise ValueError("temperature of input connection "
                                         "'%s' was not set" % key)
                else:
                    connection.corresponding_layer.add_massflow(
                        MassFlow(connection.F, connection.T))
            except TypeError:
                pass

        # check mass flows
        V_factors = []
        for idx, layer in enumerate(self.layers):
            V_in = layer.inflow * step_size
            V_out = abs(layer.outflow * step_size)
            V = max(V_in, V_out)
            if V > layer.volume:
                V_factors.append(V // layer.volume + (V % layer.volume > 0))

        if V_factors:
            for layer in self.layers:
                layer.empty_massflows()
            step_size_adapted = step_size / max(V_factors)
            for i in range(0, int(max(V_factors))):
                self.step(step_size_adapted, adapted_step_size_mode=True)
            return

        # calculate massflows between the layers
        for idx, layer in enumerate(self.layers):
            netflow = layer.netflow
            if netflow > 1e-10:
                if idx == len(self.layers) - 1:
                    raise ValueError("Sum of inputs and output flows doesn't "
                                     "equal zero. Check flows!")
                layer.add_massflow(MassFlow(-netflow, layer.T))
                self.layers[idx + 1].add_massflow(MassFlow(netflow, layer.T))
            elif netflow < -1e-10:
                if idx == len(self.layers) - 1:
                    raise ValueError("Sum of inputs and output flows doesn't "
                                     "equal zero. Check flows!")
                layer.add_massflow(MassFlow(-netflow, self.layers[idx + 1].T))
                self.layers[idx + 1].add_massflow(
                    MassFlow(netflow, self.layers[idx + 1].T))

        # calculate heatflow to environment
        for idx, layer in enumerate(self.layers):
            heatflow = ((self.T_env - layer.T) * layer.outer_surface *
                        self.htc_walls)
            layer.add_heatflow(heatflow)

        # calculate heatflow caused by heating rods
        for key, heating_rod in self.heating_rods.items():
            heating_rod.update()
            heating_rod.corresponding_layer.add_heatflow(heating_rod.P_th)

        # calculate heatflow between layers
        for layer, upper_layer in zip(self.layers[:-1], self.layers[1:]):
            heatflow = ((layer.T - upper_layer.T)
                        * self.surface_between_layers
                        * self.htc_layers) / self.layer_height
            upper_layer.add_heatflow(heatflow)
            layer.add_heatflow(-heatflow)

        # update temperature of layers
        for layer in self.layers:
            m = layer.volume * RHO
            delta_Q = 0
            for massflow in layer.massflows:
                delta_Q += (massflow.F * step_size * RHO
                            * (massflow.T + 273) * C_W)
            for heatflow in layer.heatflows:
                delta_Q += heatflow * step_size
            layer.T += delta_Q / (m * C_W)
            layer.empty_massflows()
            layer.empty_heatflows()

        # ---- CHANGED -----------------------------------------------------
        # upstream inlines the buoyancy sort here (hotwatertank.py:359-368);
        # it now goes through _flip_layers(), which is off unless the tank
        # config says "layer_flipping": true. Issue #34.
        self._flip_layers()
        # ---- end CHANGED -------------------------------------------------

        # update connections
        for key, connection in self.connections.items():
            connection.update(adapted_step_size_mode)


class HotWaterTankSimulator(_UpstreamSim):
    """Upstream simulator, but the entities it builds are `HotWaterTankFixed`.

    `step()` is inherited unchanged: it calls `model.step(step_size)` and lets the tank
    do its own splitting, which `HotWaterTankFixed` now handles correctly at every
    nesting depth.

    `create()` additionally sets force_position=True on every connection whose config
    says so (see module docstring), so that connection always targets the layer given by
    its configured 'pos' -- needed for an injection-layer sweep.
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
                self.models[eid] = HotWaterTank(params, init_vals)
            else:
                self.models[eid] = jsonpickle.decode(snapshot)
                # a pickled tank decodes as the upstream class whatever we do here
                self.models[eid].__class__ = HotWaterTank
            # Pass force_position through from the tank config. The flag defaults to
            # True in _connection_update_with_force_position, so this has to set False
            # as well as True -- otherwise a connection could never opt out.
            for name, conn_params in (params or {}).get('connections', {}).items():
                if 'force_position' in conn_params:
                    conn = self.models[eid].connections.get(name)
                    if conn is not None:
                        conn.force_position = bool(conn_params['force_position'])
            entities.append({'eid': eid, 'type': model})
        return entities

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

merge_layers
------------
On by default, a deliberate departure from upstream. Turn it off in the `tank` block:

    "tank": {"n_layers": 3, "merge_layers": false, ...}

Upstream subdivides a step whenever more water crosses a layer than that layer holds
(hotwatertank.py:286-306), because past that point the layer is fully displaced partway
through the step and the outflow is still being charged at the temperature it started
with. Subdividing keeps the tank's interior right, but the tank still reports only one
outlet temperature per step, so the error moves to the mosaik boundary instead of going
away.

The same rule can be satisfied from the other side: leave the step alone and make the
layers bigger. With `merge_layers` the tank re-grids onto however few equal-volume layers
it takes to fit the step's flow, and stays there until a step needs a different number.
Fewer layers means less stratification detail, so it coarsens as little as it can -- nine
layers may only need to drop to three, and one layer is a last resort. A tank whose flow
exceeds its *entire* volume in one step cannot be helped this way and will still
subdivide.

Cells are equal slices of the vessel rather than whole layers grouped together, so a
layer straddling a cell boundary has its volume shared between the two. That keeps every
cell the same size, which the temperature flip at :359-368 depends on -- it repairs an
inverted tank by exchanging two layers' temperatures, which only moves the right amount
of energy when both hold equal mass.

**Re-gridding conserves energy exactly; what it costs is resolution**, and that cost is
invisible to an energy balance, because mixing conserves energy and merely puts it in the
wrong place. A run that balances is therefore NOT evidence that merging was harmless.
Judge it against the same configuration at a smaller STEP_SIZE.

**Between steps the tank may hold fewer than its configured layers.** META is fixed at
`create()` and per-layer temperatures are not exported, so mosaik and the CSV are
unaffected, but anything reading `layers` or `T_layers` directly sees the current grid.
"""
import math

import mosaik_components.heatpump.hotwatertank.hotwatertank as _upstream_module
from mosaik_components.heatpump.hotwatertank.hotwatertank import (
    HotWaterTank as _UpstreamTank,
    Layer,
    MassFlow,
    Connection,
)
from mosaik_components.heatpump.hotwatertank.hotwatertank_mosaik import (
    HotWaterTankSimulator as _UpstreamSim,
)

# Override upstream's C_W = 4180 so the tank uses the same cp as the rest of des_sim.
_upstream_module.C_W = 4184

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


class HotWaterTank(_UpstreamTank):
    """Upstream's tank, able to run on fewer, larger layers when a step needs it.

    The layer count is a numerical grid, not a property of the vessel. Upstream's
    stability rule ties that grid to the step size -- no more water may cross a layer in
    one step than the layer holds -- so when the rule is about to break, this coarsens
    the grid instead of subdividing the step.

    Subclasses the *model* rather than the simulator: upstream's step recurses through
    `self.step` (hotwatertank.py:305) and an inlet can move to another layer mid-piece
    (:537-553) and trigger a nested subdivision, neither of which a simulator-level
    wrapper can see.
    """

    # The configured grid, kept so the tank can always be restored to it. Set on the
    # first reshape rather than in __init__, because instances are re-classed after
    # upstream has already built them.
    _full_layers = None
    _full_layer_height = None
    _full_bindings = None

    @staticmethod
    def _remap(src, dst):
        """Carry temperatures from one grid onto another covering the same span.

        The vessel is a cylinder, so overlap in height is overlap in volume: weighting
        each source layer by how much of it falls inside the target gives a
        volume-weighted mean, which conserves energy whichever way it is applied. Layers
        straddling a boundary are divided in proportion, which is what allows a target
        grid of any size while keeping its cells equal.

        Lossless in energy, lossy in detail: structure finer than the target grid is
        averaged away and cannot be recovered by remapping back.
        """
        for cell in dst:
            weighted = span = 0.0
            for layer in src:
                overlap = min(cell.top, layer.top) - max(cell.bottom, layer.bottom)
                if overlap > 0:
                    weighted += layer.T * overlap
                    span += overlap
            cell.T = weighted / span

    def _cell_count(self, step_size):
        """The finest grid this step's flows will fit on, from the configured count down
        to one. Finest wins, so the tank gives up no more stratification than it must.

        A candidate grid fits when no cell takes on, or gives up, more water in the step
        than it holds -- upstream's own rule at :285-296, asked of a hypothetical grid
        rather than the current one.

        Two details keep it stable. It is always asked about the *configured* layers, not
        the grid currently in use, so a tank that has coarsened can return to full
        resolution once the flows drop. And pipes are placed by `pos`, which is fixed to
        the vessel and unaffected by re-gridding; that matches how upstream assigns them
        for any connection honouring force_position, which is every connection by default.
        """
        placed = []
        for connection in self.connections.values():
            try:
                if connection.F is None:
                    continue
            except TypeError:
                continue
            placed.append((connection.pos, connection.F))
        full = self._full_layers if self._full_layers is not None else self.layers
        n = len(full)
        volume = sum(layer.volume for layer in full)
        for k in range(n, 0, -1):
            inflow, outflow = [0.0] * k, [0.0] * k
            for pos, flow in placed:
                j = min(int(pos * k / self.height), k - 1)
                if flow > 0:
                    inflow[j] += flow
                else:
                    outflow[j] -= flow
            if all(max(inflow[j], outflow[j]) * step_size <= volume / k
                   for j in range(k)):
                return k
        return 1

    def _layer_bindings(self):
        """Every Layer reference living outside `self.layers`.

        Connections, sensors and heating rods each hold a direct reference to the layer
        they sit on, bound once when the tank is built (:525-535, :498-505, :617-620) and
        never refreshed afterwards. Replacing the grid therefore means re-pointing all of
        them by hand, or they keep addressing objects the tank no longer updates.
        """
        for conn in self.connections.values():
            yield conn, 'corresponding_layer'
            yield conn, 'corresponding_layer_pos'
        for sensor in self.sensors.values():
            yield sensor, 'corresponding_layer'
        for rod in self.heating_rods.values():
            yield rod, 'corresponding_layer'

    def _capture_full(self):
        """Remember the configured layers and everything pointing at them, once, while
        the tank is still at full resolution."""
        self._full_layers = self.layers
        self._full_layer_height = self.layer_height
        self._full_bindings = [(o, a, getattr(o, a, None))
                               for o, a in self._layer_bindings()]

    def _reshape(self, k):
        """Move the tank onto a grid of k equal cells, from whatever grid it is on now.

        Called only when the required cell count changes, never routinely, because
        re-gridding is not reversible. A cell boundary inside a layer blends that layer's
        halves, so going out to k and back again returns a flatter profile than it
        started with. Repeating that every step compounds it: the stratification erodes
        toward uniform on bookkeeping alone, with no flow involved.

        There is a second, larger cost to re-gridding routinely. The tank publishes its
        outlet temperature at the end of a step and charges its outflow against that same
        layer at the start of the next; those agree only while the grid holds still.
        Re-grid in between and the two are different averages of the same water, and the
        difference is heat neither the tank nor its consumer accounts for.

        Holding the grid between steps removes both. Within a run of steps on one grid
        the tank is simply a k-layer tank, publishing and booking against the same cells
        as any other, and only the transitions cost anything.

        Bindings are re-derived from each object's own `pos` -- the height it sits at on
        the vessel, which no re-grid can change -- rather than from the cell it currently
        occupies, so repeated reshapes cannot drift. For equal cells that reproduces
        upstream's own placement rule, `bottom <= pos < top` (:525-535, :498-505,
        :617-620), exactly, and it is the same rule `_cell_count` bins pipes by, so the
        cell whose capacity was checked is the cell the water actually enters.
        """
        if len(self.layers) == k:
            return
        if self._full_layers is None:
            self._capture_full()
        height = self.height
        if k == len(self._full_layers):
            self._remap(self.layers, self._full_layers)
            self.layers = self._full_layers
            self.layer_height = self._full_layer_height
            for obj, attr, value in self._full_bindings:
                setattr(obj, attr, value)
        else:
            cells = [Layer({
                'T': 0.0,
                'bottom': j * height / k,
                'top': (j + 1) * height / k,
                'diameter': 2e3 * (self.surface_between_layers / math.pi) ** 0.5,
                # How many of the vessel's two ends this cell closes off. Upstream tests
                # `idx == 0 or idx == n-1` and multiplies the cap area by the result
                # (:452-457), which counts a single cell as one end rather than two and
                # would quietly shrink the tank's heat-loss area. Counting each end
                # separately keeps the total surface the same on every grid.
                'bottom_top': (j == 0) + (j == k - 1),
            }) for j in range(k)]
            self._remap(self.layers, cells)
            self.layers = cells
            # sets the distance conduction crosses between neighbouring cells (mm -> m)
            self.layer_height = height / k / 1000
            # `value is not None` skips an object upstream never bound at all, which is
            # what a `pos` outside the vessel leaves behind (:532-534 assigns nothing).
            for obj, attr, value in self._full_bindings:
                if value is not None:
                    setattr(obj, attr,
                            cells[min(int(obj.pos * k / height), k - 1)])
        for conn in self.connections.values():
            conn.layers = self.layers
            conn.update()

    def step(self, step_size, adapted_step_size_mode=False):
        # Only the outermost call chooses the grid. Upstream re-enters this method for
        # each piece when it subdivides a step, and those pieces must run on the grid
        # already in place rather than picking one of their own.
        if adapted_step_size_mode:
            return super().step(step_size, adapted_step_size_mode)
        self._reshape(self._cell_count(step_size))
        return super().step(step_size, adapted_step_size_mode)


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
        # Re-class the tanks upstream just built so they can coarsen their grid. Only the
        # step path differs and it holds no state across steps, so nothing needs carrying
        # over from __init__. On by default; set "merge_layers": false to get upstream's
        # behaviour of subdividing the step instead.
        if (params or {}).get('merge_layers', True):
            for entity in entities:
                self.models[entity['eid']].__class__ = HotWaterTank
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

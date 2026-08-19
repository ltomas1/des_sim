import pytest
from mosaik_components.heatpump.hotwatertank.hotwatertank import HotWaterTank
from des_sim.models.hotwatertank_mosaik import HotWaterTankFixed

C = 4184.0        # J/(kg K)
DT = 900          # s, one mosaik step
LIFT = 2.0        # K, the heat pump's fixed temperature rise
FLOWS = (0.3, 0.8, 1.5)


def run(flow, n_steps, cls, show=False):
    params = {
        'height': 2500,
        'volume': 1000,
        'n_layers': 3,
        'htc_walls': 0.0,
        'htc_layers': 0.0,
        'T_env': 20.0,
        'connections': {'hp_out': {'pos': 0}, 'hp_in': {'pos': 2499}},
    }
    t = cls(params, {'layers': {'T': 40}})
    out, inn = t.connections['hp_out'], t.connections['hp_in']

    # hotwatertank.py:281 books the water leaving the tank at out.T. Patch the base
    # class, not the instance: HotWaterTankFixed.step pins the buffer and only then
    # calls super(), so this is the one hook that sees what :281 sees for both models.
    # It runs once per piece.
    used = []
    base_step = HotWaterTank.step

    def spy(self, step_size, adapted_step_size_mode=False):
        used.append(out.T)
        return base_step(self, step_size, adapted_step_size_mode)

    HotWaterTank.step = spy

    Q = flow * C * LIFT * DT
    gained_total = 0.0
    L_prev = t.layers[0].T      # the tank's real outlet temperature, end of last step

    if show:
        print('\n%s, flow %.2f l/s -> %.0f l per step, layer holds %.0f l'
              % (cls.__name__, flow, flow * DT, t.layers[0].volume))
        print(' step  pieces   T_told   T_used  under-rep    drift      gap'
              '     gained-Q   flow*C*gap*DT')

    try:
        for i in range(n_steps):
            T_told = out.T
            del used[:]
            before = sum(lyr.volume * C * lyr.T for lyr in t.layers)
            out.F, inn.F, inn.T = -flow, flow, T_told + LIFT
            t.step(DT)
            seen = used[1:] or used   # the outer call's reading is discarded if it split
            T_used = sum(seen) / len(seen)
            gained = sum(lyr.volume * C * lyr.T for lyr in t.layers) - before
            gained_total += gained
            if show:
                print('%5d %7d %8.4f %8.4f %10.4f %8.4f %8.4f %12.2f %15.2f'
                      % (i, len(seen), T_told, T_used,
                         L_prev - T_told,   # what the report hid at the end of last step
                         T_used - L_prev,   # how far the booking drifted during this one
                         T_used - T_told,
                         gained - Q, flow * C * (T_told - T_used) * DT))
            L_prev = t.layers[0].T
    finally:
        HotWaterTank.step = base_step

    return Q * n_steps, gained_total


@pytest.mark.parametrize('flow', FLOWS)
def test_fixed_tank_gains_what_the_pump_delivers(flow):
    heat_in, gained = run(flow, 5, HotWaterTankFixed)
    assert gained == pytest.approx(heat_in, rel=1e-9)


@pytest.mark.parametrize('flow', FLOWS[1:])
def test_upstream_tank_leaks_without_the_fix(flow):
    """The control. Without this the test above is vacuous -- it would pass just the
    same if HotWaterTankFixed did nothing at all."""
    heat_in, gained = run(flow, 5, HotWaterTank)
    assert gained < 0.99 * heat_in


if __name__ == '__main__':
    for cls in (HotWaterTank, HotWaterTankFixed):
        for flow in FLOWS:
            heat_in, gained = run(flow, 5, cls, show=True)
            print('heat in %.1f J, tank got %.1f J, missing %+.2f%%'
                  % (heat_in, gained, 100 * (heat_in - gained) / heat_in))

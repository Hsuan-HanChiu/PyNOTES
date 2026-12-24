"""Cheapest column by trying each tray layout, with IPOPT choosing reflux and boilup.

For a given layout the TAC follows the reboiler duty, which is smooth, so IPOPT can
minimize it. Only the layout is left to search. Compare with column_tac.json, where
PSO searches all four variables at once.

    python column_trays.py results_folder
"""
import json
import logging
import os
import sys

from Pynotes.Idaes_commander import link2idaes
from Pynotes.Idaes_economics import cost_report
from Pynotes.Idaes_optimize import optimize_idaes

logging.getLogger("idaes").setLevel(logging.WARNING)
here = os.path.dirname(os.path.abspath(__file__))
out = sys.argv[1]
with open(os.path.join(here, "column_duty_ipopt.json")) as f:
    config = json.load(f)
model = link2idaes(os.path.join(here, config.pop("model")))

table = []
for n_trays in range(8, 17, 2):
    for feed_tray in (n_trays // 2, n_trays // 2 + 1):
        layout = f"{n_trays} trays, feed on {feed_tray}"
        try:
            if model.rebuild(n_trays=n_trays, feed_tray=feed_tray) != 0:
                raise RuntimeError(model.message)
            best = optimize_idaes(model, folder=os.path.join(out, layout), **config)["best"]
        except Exception as err:
            print(f"{layout}: failed, {err}")
            continue
        report = cost_report(model)
        table.append((report["TAC"], layout))
        print(f"{layout}: TAC {report['TAC']} kUSD/year, "
              f"reflux {best['variables']['fs.D101.condenser.reflux_ratio']:.3f}, "
              f"boilup {best['variables']['fs.D101.reboiler.boilup_ratio']:.3f}")
print("Cheapest:", min(table))

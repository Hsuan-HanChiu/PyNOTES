---
name: pynotes-aspen
description: Run, cost and optimize Aspen Plus files (.apw, .bkp) with PyNOTES through COM. Use when the user names Aspen Plus or gives an Aspen file. Needs Windows with Aspen Plus installed. For IDAES flowsheets use pynotes-idaes.
---

# PyNOTES with Aspen Plus

Needs Windows, a licensed Aspen Plus and `pip install pywin32`. On any other system, say
so and stop; the scripts can be written but not tested there.

Run from the repository root with `PYTHONPATH` set to it, or after `pip install -e .`.

Start from `Examples/Simulator-oriented optimization/` (README and `main4simu.py`):
`link2aspen(file)` opens the file, `var_input` writes inputs with `Tree.FindNode` and runs,
`get_status(aspen)` checks convergence, `TAC_cal(aspen)` gives kUSD/year and
`Aspen_saving` saves the best case.

## Known points

Found by reading the code and by running it on a stand-in for the Aspen object, not on a
real Aspen Plus. Ask the user before changing these files.

- `link2aspen` always opens version 37.0 (V11), whatever `Dispatch` says. Other versions
  need the number in `Aspen_commander.py` changed: V12 38.0, V12.1 39.0, V14 40.0.
- `TAC_cal` logs an error for each block it leaves out. Tell the user which ones. An `RBatch`
  block needs `TAC_cal(aspen, batch={"B1": (r_time, liq_hold)})`.
- A TAC from before December 2026 is not comparable: coolers, condensers, compressors, pumps,
  reactors and `Flash2` duties were wrong or missing, and some utility prices changed.
- Utility prices are the constants at the top of `Economics.py`, with their source.
- A whole-number variable with a range of 2 or less never moves in PSO.
- `Fuzzy.py` and `Pareto_plot.py` run on import; edit and run them as scripts.

---
name: pynotes-aspen
description: Run, cost and optimize Aspen Plus files (.apw, .bkp) with PyNOTES through COM. Use when the user names Aspen Plus or gives an Aspen file. Needs Windows with Aspen Plus installed. For IDAES flowsheets use pynotes-idaes.
---

# PyNOTES with Aspen Plus

Needs Windows, a licensed Aspen Plus and `pip install pywin32`. On any other system, say
so and stop; the scripts can be written but not tested there.

`Aspen_commander.py` imports its neighbours by bare name, so both folders must be on the
path:

```bat
set PYTHONPATH=C:\path\to\PyNOTES;C:\path\to\PyNOTES\Pynotes
```

Start from `Examples/Simulator-oriented optimization/` (README and `main4simu.py`):
`link2aspen(file)` opens the file, `var_input` writes inputs with `Tree.FindNode` and runs,
`get_status(aspen)` checks convergence, `TAC_cal(aspen)` gives kUSD/year and
`Aspen_saving` saves the best case.

## Known points

Found by reading the code and by calling `Economics.py` directly, not by running Aspen.
Do not change these files unless the user asks.

- `link2aspen` always opens version 37.0 (V11), whatever `Dispatch` says. Other versions
  need the number in `Aspen_commander.py` changed: V12 38.0, V12.1 39.0, V14 40.0.
- `main4simu.py` calls `get_status()` without `aspen`, sets `PSO(d=2)` for four variables,
  and returns `[obj, status]` where PSO needs one number. Correct these in your copy:
  `get_status(aspen)`, `d=4`, `return obj`.
- `Economics.exchanger` gives NaN capital for a cooler (negative duty), so `TAC_cal` is NaN
  for a flowsheet with a cooling `Heater` block. Check for NaN before trusting an optimum.
- `Economics.column` prices the condenser with the tray area instead of the condenser area.
- `Economics.compressor` divides its input by 1000, and `getvar_compressor` is documented
  as kW. Check a compressor cost by hand.
- `Fuzzy.py` and `Pareto_plot.py` run on import; edit and run them as scripts.

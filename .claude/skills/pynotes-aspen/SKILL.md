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

`cost_report(aspen)` gives the cost of each block with its sizes, in the same form as for
IDAES: read `errors` and `uncosted`, and use it for techno-economic analysis (pynotes-tea).
In an optimization use `TAC_cal`, which adds a penalty of 10^8 where the report gives an error.

`Aspen_reader.read_equipment(aspen)` gives the list of equipment that `TAC_cal` prices, each
with its sizes and units, and a dictionary of the blocks left out with the reason.

On a new computer or Aspen Plus version, check the unit numbers once with a solved file:

```python
from Pynotes.Aspen_commander import link2aspen
from Pynotes.Units import check_units
aspen, _ = link2aspen("Example.apw")
aspen.Engine.Run2()
print(check_units(aspen))   # True if every value agrees in two units
```

## Known points

Found by reading the code and by running it on a stand-in for the Aspen object, not on a
real Aspen Plus. Ask the user before changing these files.

- `link2aspen` always opens version 37.0 (V11), whatever `Dispatch` says. Other versions
  need the number in `Aspen_commander.py` changed: V12 38.0, V12.1 39.0, V14 40.0.
- `TAC_cal` logs an error for each block it leaves out. Tell the user which ones. An `RBatch`
  block needs `TAC_cal(aspen, batch={"B1": (r_time, liq_hold)})`.
- `Units.ReadError` names the block and path of a missing result. Check that the run converged.
- Two `Heater` blocks joined by one heat stream, with equal duties, are priced as one heat
  exchanger. Its U comes from `U_PROCESS` in `Aspen_reader.py`, taken from Aspen Calculator
  V9.6; two of the values are marked uncertain there. Other uses of heat streams are priced with
  utilities, and logged.
- A TAC from before December 2026 is not comparable: coolers, condensers, compressors, pumps,
  reactors and `Flash2` duties were wrong or missing, and some utility prices changed.
- Utility prices are the constants at the top of `Economics.py`, with their source.
- A whole-number variable with a range of 2 or less never moves in PSO.
- `TAC_cal` stops with `UnboundLocalError` if a `Heater` crosses temperature with its utility,
  such as heating from 20 to 260 degC. `cost_report` gives an error for that block.
- `Fuzzy.py` and `Pareto_plot.py` run on import; edit and run them as scripts.

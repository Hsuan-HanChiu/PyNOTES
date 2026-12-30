---
name: pynotes-idaes
description: Run, cost (TAC) and optimize IDAES process flowsheets with PyNOTES. Use when the user has or wants an IDAES/Pyomo flowsheet and asks to solve it, change inputs, get total annual cost, optimize operating conditions or tray numbers, or draw a Pareto front. For Aspen Plus files use pynotes-aspen.
---

# PyNOTES with IDAES

Run everything from the repository root (or after `pip install -e ".[idaes]"`).
Each command prints one JSON object on stdout. Exit code 0 is success, 1 is not
converged or nothing feasible, 2 is wrong input with an `error` text.

```bash
python -m Pynotes.Idaes_cli check                       # IDAES and IPOPT ready?
python -m Pynotes.Idaes_cli inspect MODEL.py            # units, inputs, status
python -m Pynotes.Idaes_cli run MODEL.py --set 'fs.H101.outlet.temperature[0]=95 degC' \
                                         --get 'fs.H101.heat_duty[0] kW'
python -m Pynotes.Idaes_cli cost MODEL.py               # TAC by unit, kUSD
python -m Pynotes.Idaes_cli optimize CONFIG.json --out NEW_FOLDER
```

If `check` fails: `pip install idaes-pse && idaes get-extensions`.

## Steps

1. **Model file.** A Python file with `build(**kwargs)` that returns a `ConcreteModel`
   with 0 degrees of freedom, initialized. Copy the pattern of
   `Examples/IDAES-oriented optimization/flash_model.py` or `column_model.py`.
   Things that change the equations (number of trays, feed tray) are arguments of `build`.
2. **`inspect`** and take the variable paths from its `inputs`. Do not guess paths.
   Only listed inputs can be set; everything else is a result.
3. **`run`** at a few points in the range you will search, before optimizing.
4. **`cost`** if TAC is the objective. Read `errors`, `uncosted` and `notes`, and tell the
   user about them: `uncosted` units (turbines, some reactors) are not in the TAC.
5. **`optimize`**, then check the result as described below.

## Units

Costs use the units of `Units.py` for both simulators: degC, barg, kW, m, m2, m3, m3/s. A path
without units is read and set in the units of the model, often K, Pa and W; `inspect` shows
them. Better give them: `--get 'fs.H101.inlet.pressure[0] barg'`, `"units": "degC"` in a config,
or `model.get(path, Units.PRESSURE_BARG)` in Python. `degC` and `barg` have a zero of their own:
use `K` and `bar` for a difference, such as a pressure drop.

## Optimization config

```json
{
  "model": "column_model.py",
  "variables": [
    {"path": "fs.D101.condenser.reflux_ratio", "lb": 0.8, "ub": 4, "decimal": 3},
    {"build_arg": "n_trays", "lb": 8, "ub": 20, "decimal": 0}
  ],
  "objective": "TAC",
  "constraints": [
    {"path": "fs.D101.condenser.distillate.mole_frac_comp[0,benzene]", "lb": 0.90}
  ],
  "method": "pso", "iterations": 8, "population": 10, "seed": 1
}
```

- `model` is relative to the config file. Variables, objectives and constraints take `units`.
- `objective`: `"TAC"`, `{"path": ..., "sense": "min|max"}`, or `{"function": "name", "sense": ...}`
  for a function `name(model)` in the model file. `nsga2` takes a list of two or more.
- **Always constrain the product** (purity, flow or recovery) when minimizing TAC or duty.
  Otherwise the optimum is a plant that makes nothing.
- `costing`: `CEPCI`, `payback`, `flash_residence_min`, `column_f_factor`,
  `column_diameter`, `liquid_density`.

| Method | Use it for |
|---|---|
| `ipopt` | Smooth objective, continuous variables. Fastest and most exact. Not for TAC. |
| `pso` | TAC, integers, build arguments. Runs = population x (iterations + 1). |
| `bo` | Few variables and slow models. Runs = iterations + 1. |
| `sa` | Alternative to `pso`. Stops after 10 rejected moves in a row, often too early. |
| `nsga2` | Two or more objectives. |

For a column, prefer the way of `column_trays.py`: loop over tray layouts and let `ipopt`
choose reflux and boilup in each. In that example it found 299 kUSD/year, while a
56-run `pso` over all four variables stopped at 348 kUSD/year.

## Check before reporting

- `converged` false: nothing was feasible. Report `closest`, do not present it as a result.
- `at_bound` not empty: the range may be too narrow. Widen it, or say so.
- `pso`, `sa`, `bo` and `nsga2` do not prove an optimum. Repeat with another `seed`, or
  compare with `ipopt` on a related smooth objective, before calling a point the best.
- `history.csv` has every run in real units. `algorithm_log*` is scaled to 0..1; ignore it.
- State the cost basis: 8000 h/year, utility prices from the top of `Economics.py`, no raw material or product value in TAC, and the
  assumptions listed in `notes` (such as liquid density or column diameter).

## From Python

```python
from Pynotes.Idaes_commander import link2idaes, Idaes_saving
from Pynotes.Idaes_economics import TAC_cal, cost_report
from Pynotes.Idaes_optimize import optimize_idaes

model = link2idaes("column_model.py", build_args={"n_trays": 12, "feed_tray": 6})
model.set("fs.D101.condenser.reflux_ratio", 2.0)
if model.run() == 0:                      # 0 converged, 1 not, as for Aspen
    print(model.get("fs.D101.reboiler.heat_duty[0]", "kW"), TAC_cal(model))
```

`model.reset()` goes back to the start point; do it between runs that should not
influence each other.

## When a run fails

- "degrees of freedom": compare `inputs` with what the unit needs; fix or free variables
  in `build`.
- `infeasible` or `maxIterations`: `run` has already tried 5 and 20 smaller steps from the
  start point. Check that the point is possible, or improve the start values in `build`. A failed run puts the previous values back.
- `temperature cross with the utility` or `no cooling utility`: outside the utilities of
  `Economics.py` (steam up to 254 degC, propylene down to -46 degC).
- IPOPT saying `optimal` only means the equations hold. Check that the numbers make sense
  (two phases in a flash, material and energy balance), above all with cubic equations of state.

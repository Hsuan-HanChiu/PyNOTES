# Example for IDAES-oriented optimization

IDAES flowsheets are Python, so this runs on Windows, Linux and macOS without a license.

```bash
pip install -e ".[idaes]"
idaes get-extensions        # IPOPT
```

| File | What it shows |
|---|---|
| `flash_model.py` | Heater and flash, benzene/toluene |
| `flash_pareto.json` | NSGA-II: TAC against benzene in the vapour |
| `recycle_model.py`, `recycle_tac.json` | A recycle: first guess, mixer pressure, PSO on TAC |
| `column_model.py` | Tray column; trays and feed tray are arguments of `build` |
| `column_tac.json` | PSO on TAC with four variables, like the Aspen Plus example |
| `column_duty_ipopt.json` | IPOPT: least reboiler duty at 90 % purity |
| `column_trays.py` | Each tray layout with IPOPT, then the cheapest |

```bash
cd "Examples/IDAES-oriented optimization"
python -m Pynotes.Idaes_cli inspect column_model.py
python -m Pynotes.Idaes_cli cost column_model.py
python -m Pynotes.Idaes_cli optimize column_duty_ipopt.json --out results_ipopt
python column_trays.py results_trays
```

## From Aspen Plus to IDAES

| Aspen Plus | IDAES |
|---|---|
| `aspen, path = link2aspen("a.apw")` | `model = link2idaes("a.py")` |
| `aspen.Tree.FindNode(path).value = v` | `model.set(path, v, "kW")` |
| `aspen.Engine.Run2()`, `get_status(aspen)` | `model.run()`: 0 converged, 1 not |
| `aspen.Tree.FindNode(path).value` | `model.get(path, "kW")` |
| `TAC_cal(aspen)` | `TAC_cal(model)` or `cost_report(model)` |
| `Aspen_saving(...)` | `Idaes_saving(model, "best.json.gz")` |

## Which search to use

At 90 % purity on both ends (idaes-pse 2.14):

| Search | Result | TAC (kUSD/year) |
|---|---|---|
| `column_tac.json`, 56 runs of PSO | 8 trays, feed on 5 | 348 |
| `column_trays.py` | 14 trays, feed on 7 | 299 |

PSO with a small budget stays far from the optimum here. Use IPOPT for the continuous
variables when you can.

## What the TAC contains

The correlations of `Economics.py` with 8000 h/year, CEPCI 821.1 and 3 years payback, as for
Aspen Plus. Not contained: raw materials, products and turbines; units left out are
listed under `uncosted`. A column diameter is sized from an F-factor of 1.2 Pa^0.5, and the
liquid density is 800 kg/m3 if the model has none. Both can be changed under `costing`.

---
name: pynotes-design
description: Design a chemical process from a short case file with the words of Aspen Plus (RADFRAC, FLASH2, HEATX, RCSTR, RPLUG...). Use when the user describes a process, column, flash, reactor or exchanger and wants it solved with IDAES, costed (TAC), improved, or passed on to Aspen Plus. No Python code is needed. For the user's own IDAES model use pynotes-idaes; for an existing Aspen file use pynotes-aspen.
---

# Design a process from a case file

You write one JSON file. The commands do the rest. Run them from the repository root. Each prints
one JSON object; exit code 0 is success, 1 not converged, 2 a mistake in the input, with the
reason in `error`.

```bash
python -m Pynotes.Design blocks RADFRAC          # inputs of a block type (all types: no name)
python -m Pynotes.Design check  case.json        # finds mistakes, in a second
python -m Pynotes.Design run    case.json        # solve with IDAES: streams and blocks
python -m Pynotes.Design cost   case.json        # TAC by unit, kUSD/year
python -m Pynotes.Design scan   case.json --over "T1.NSTAGE=[18,22,26]" --get TAC --get T1.QN
python -m Pynotes.Design optimize config.json --out NEW_FOLDER
python -m Pynotes.Design aspen  case.json --out case.inp       # input file for Aspen Plus
python -m Pynotes.Design verify case.json --out NEW_FOLDER     # runs Aspen Plus, compares
```

`--set T1.MOLE-RR=2.5` changes an input for `check`, `run`, `cost`, `scan`, `aspen` and `verify`;
`--save new.json` stores the changed case. If IDAES is missing:
`pip install -e ".[idaes]" && idaes get-extensions`.

## Follow these steps in order

1. **Ask for what is missing**: components, feed (temperature, pressure, flow, composition), what
   the product must be. Do not invent kinetics (`PRE-EXP`, `ACT-ENERGY`, `EXP`); ask for them, or
   use `RSTOIC` with a conversion.
2. **Copy the nearest example** from `Examples/Case files/` and change it: `column.json`,
   `flash_recycle.json` (recycle, pump, mixer), `hda.json` (reactor).
3. **`check`** until it says `"ok": true`. It lists all mistakes at once.
4. **`run`.** Look at the products and at `balance.element_error` (must be below 1e-5).
5. **`cost`.** Read `errors`, `uncosted` and `notes`. If one of them is not empty, tell the user.
6. **Improve**: `scan` one or two inputs first, then `optimize`.
7. **Show the user** the case, products, duties, TAC and the limits below that apply.
8. **Only if the user has Aspen Plus** and agrees with the IDAES result: `aspen` or `verify`.

## The case file

```json
{
  "COMPONENTS": ["benzene", "toluene"],
  "PROPERTIES": "IDEAL",
  "STREAMS": {
    "F": {"TEMP": 95, "PRES": 1.2, "MOLE-FLOW": 144, "MOLE-FRAC": {"benzene": 0.5, "toluene": 0.5}}
  },
  "BLOCKS": {
    "T1": {"TYPE": "RADFRAC", "IN": "F", "OUT": {"D": "D", "B": "B"},
           "NSTAGE": 22, "FEED-STAGE": 11, "PRES1": 1.013, "DP-STAGE": 0.007,
           "MOLE-FRAC-D": {"benzene": 0.99}, "MOLE-FRAC-B": {"toluene": 0.99}}
  }
}
```

- Units are always degC, bar (absolute), kmol/hr, kW, m, m2, m3, kW/m2/K, kJ/mol. Convert first.
- `STREAMS` has the feeds. All other streams are made by the block that has them in `OUT`.
- Names have at most 8 letters or digits.
- `PROPERTIES`: `IDEAL` for similar molecules at low pressure, `PENG-ROB` for hydrocarbons and gases
  at higher pressure (slower: a column takes about a minute).
- **Column**: stage 1 is the condenser, stage `NSTAGE` the reboiler. Give exactly two of `MOLE-RR`,
  `MOLE-D`, `MOLE-B`, `D:F`, `MOLE-BR`, `Q1`, `QN`, `MOLE-FRAC-D`, `MOLE-FRAC-B`, `RECOV-D`. The two
  purities are the best choice for a design: every run then meets the product.
- **Recycle**: put a first guess of one stream of the loop in `STREAMS`, and leave a purge or
  product by which everything can get out.
- Results have the same names: `T1.QN`, `T1.MOLE-FRAC-D.benzene`, `D.MOLE-FLOW`, `D.TEMP`.

## Optimize

```json
{
  "case": "column.json",
  "variables": [{"input": "T1.NSTAGE", "lb": 18, "ub": 34, "decimal": 0},
                {"input": "T1.FEED-STAGE", "lb": 8, "ub": 16, "decimal": 0}],
  "objective": "TAC",
  "constraints": [{"result": "D.TEMP", "lb": 45}],
  "method": "pso", "iterations": 3, "population": 5, "seed": 1
}
```

- `objective` is `"TAC"` or `{"result": "T1.QN", "sense": "min"}`. `nsga2` takes a list of two.
- Fix the product by purity specifications in the case or by `constraints`. Otherwise the best
  plant is one that makes nothing.
- `best_case.json` in the folder is the improved case, ready for all commands.
- `at_bound` not empty: widen the range and run again. The methods do not prove an optimum: say
  "best found", and compare with a `scan` around it.
- For the return on investment or a selling price go on with pynotes-tea.

## When something fails

| Message | Do this |
|---|---|
| `the closest is ...` | The purities need more `NSTAGE`, another `FEED-STAGE`, or are too strict |
| `no solution found for ...` | Begin with an easier value and change it with `--set` in steps |
| `the recycle did not close` | Add a purge, or a better first guess |
| `temperature cross with the utility`, `no utility` | No steam above 254 degC and no furnace in the cost part |
| `No ... data for` a component | Check the name; components without data cannot be used |

Do not change the Python code to make a case run. Tell the user what failed.

## Limits. Tell the user those that matter

- **No activity model (NRTL, UNIQUAC) yet.** Ethanol/water, water/organics, acids and other
  azeotropic or non-ideal liquids are wrong with `IDEAL` and `PENG-ROB`. Say so and do not design them.
- A column has one feed, no side draws, and equilibrium stages (no tray efficiency). `NSTAGE` >= 5.
- `PENG-ROB` has no interaction parameters. There is no compressor and no equilibrium reactor.
- Pressure drops are inputs. No column hydraulics; the cost part estimates the diameter.
- **The Aspen Plus part has never run on a real Aspen Plus.** `aspen` writes text that a person must
  open and check. Report messages of Aspen Plus as they are.

## Aspen Plus

`verify` needs Windows, Aspen Plus and `pip install pywin32`. It solves the case with IDAES, writes
the input file with the IDAES profile as start values, runs it, and if a column does not
converge tries more iterations, the Newton algorithm, and last the reflux ratio and distillate of
IDAES in place of the purities. Then it lists the values of both programs; `ok` is false where they
differ by more than 2 degC, 3 % of a flow, 0.01 in a mole fraction or 5 % of a duty. Explain those
rows, do not hide them. Other versions: `--version V10`, `V11`, `V12`. Components without a known
alias need `"ASPEN-ID": {"furfural": "C5H4O2"}` in the case.

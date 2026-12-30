# Case files: one description for IDAES and Aspen Plus

A case file is a JSON file with the inputs and names of Aspen Plus. PyNOTES solves it with IDAES,
costs and optimizes it, and writes the same case as an Aspen Plus input file.

```bash
pip install -e ".[idaes]" && idaes get-extensions
python -m Pynotes.Design run "Examples/Case files/column.json"
python -m Pynotes.Design cost "Examples/Case files/column.json"
python -m Pynotes.Design optimize "Examples/Case files/column_tac.json" --out result
python -m Pynotes.Design aspen "Examples/Case files/column.json" --out column.inp
```

| File | Content |
|---|---|
| `column.json` | Benzene/toluene column with two purities |
| `column_tac.json` | Stages and feed stage with the lowest TAC for it: 419.0 instead of 427.6 kUSD/year |
| `flash_recycle.json` | Heater, flash, splitter, pump and mixer with a recycle |
| `hda.json` | Adiabatic plug flow reactor with kinetics, cooler and flash |

`python -m Pynotes.Design blocks` lists all block types and inputs. `.claude/skills/pynotes-design`
has the instructions for an LLM.

## What IDAES needs for a column, compared with RadFrac

| Aspen Plus RadFrac | In the case file | In IDAES (TrayColumn) |
|---|---|---|
| Number of stages, with condenser and reboiler | `NSTAGE` | `number_of_trays` = NSTAGE - 2 |
| Feed stage, On-Stage | `FEED-STAGE` | `feed_tray_location` = FEED-STAGE - 1; one feed, with a tray above and below it |
| Condenser Total / Partial-Vapor | `CONDENSER` | `condenser_type`; partial: all liquid is reflux, the temperature is a result |
| Stage 1 pressure | `PRES1` | pressure of the condenser outlet |
| Stage pressure drop | `DP-STAGE` | `deltaP` of every tray and the reboiler, with the other sign |
| Two operating specs | two of `MOLE-RR`, `MOLE-D`, `MOLE-B`, `D:F`, `MOLE-BR`, `Q1`, `QN` | two fixed variables |
| Design Specs / Vary for purity, recovery | `MOLE-FRAC-D`, `MOLE-FRAC-B`, `RECOV-D` | the same two variables; no outer loop, as all equations are solved at once |
| Property method | `PROPERTIES` | a property package with all its parameters |
| Estimates (optional) | not needed | **needed**: temperature, flows and compositions of every stage |
| Convergence: algorithm, iterations | not needed | IPOPT, started close to the solution |
| Murphree efficiency, side draws, more feeds | not available | not in TrayColumn |

The two things that Aspen Plus does silently and IDAES does not:

1. **Degrees of freedom.** IDAES solves equations, so exactly as many variables must be fixed as are
   free. PyNOTES adds the RadFrac inputs as variables and `check` asks for exactly two specifications.
2. **A start point.** IDAES begins every tray at the state of the feed, which fails for long or
   sharp columns. `Column_start.py` first calculates all stages with Raoult's law and hands the
   profile to IDAES. The same profile goes to Aspen Plus as `T-EST`.

## Accuracy

`tests/test_case.py` compares the IDAES results with equations written separately: every stage of
columns with random inputs (equilibrium, material and heat), flashes with ideal and Peng-Robinson
properties, exchangers (LMTD), stirred tank and plug flow reactors with kinetics, adiabatic
conversion and a recycle. They agree within 0.5 %. Component data come from the package `chemicals`
(Perry's Handbook, 8th edition; Poling) and agree with handbook boiling points and heats.

IDAES rounds off the bubble and dew point so that the equations stay smooth. With nearly pure
products heat is lost: 2 % in one of the test columns, with the rounding already at 0.0001 K instead of
the 0.01 K of IDAES. PyNOTES therefore goes down to 0.000001 K once a block is solved.

**Not tested:** the Aspen Plus input file and `verify` on a real Aspen Plus.

**Not covered:** activity models (NRTL, UNIQUAC), so no ethanol/water or other non-ideal liquids;
compressors; equilibrium reactors; furnaces in the cost part.

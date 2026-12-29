---
name: pynotes-tea
description: Techno-economic analysis with PyNOTES - internal rate of return or minimum selling price from capital and operating costs. Use after a TAC from IDAES or Aspen Plus, or when the user gives the costs and asks for IRR, MSP or MRSP.
---

# PyNOTES techno-economic analysis

Start from the cost report of a solved flowsheet. Do not copy TCC and TOC by hand.

```python
from Pynotes.Idaes_economics import cost_report     # Aspen Plus: Pynotes.Aspen_commander
from Pynotes.Report import tea

report = cost_report(model)
result = tea(report,
             products={"A": (100.0, None), "B": (20.0, 1.1)},   # (kg/h, USD/kg)
             raw_materials={"feed": (130.0, 0.4)}, wastes={"water": (10.0, 0.05)},
             target_IRR=0.15)
```

- `minimum_price` (USD/kg) is the lowest price of the product without one. With all prices
  given, `IRR` is the return; `solve_for="A"` then also gives the lowest price of A.
- `IRR` is `None` if the money is never earned back.
- `ReportError`: a unit has no price, or an input does not fit. Fix that unit first; do not
  go on with a partial cost.
- Flows and prices of raw materials, products and wastes are not in the TAC. Ask the user for
  the prices, and take the flows from the solved flowsheet.
- **Pass on `warnings`**: units left out of the cost, missing raw material or waste cost.
- `Nnp`, the equipment that needs operators, is counted from the report by the rule of Turton
  (no pumps or vessels). It sets the labour cost, which can outweigh the utilities in a small
  plant. Pass `Nnp=` for units that are not in the report, and `P` for steps with solids.
- The other arguments have the values of `Examples/TEA/TEA_main.py`. `Proj_life` counts from
  the start of construction, so 12 with `Cons_per=2` is 10 years of operation.
- Report the price together with TMC, TWC, CEPCI and the target IRR (`basis`).

Costs from elsewhere: `TEA.TEA([Revenue, TCC, TOC, TMC, TWC], ...)` returns the IRR for sums in
kUSD and kUSD/year. `nan` or `-1.0` means that the money is never earned back.

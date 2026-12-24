---
name: pynotes-tea
description: Techno-economic analysis with PyNOTES - internal rate of return or minimum selling price from capital and operating costs. Use after a TAC from IDAES or Aspen Plus, or when the user gives the costs and asks for IRR, MSP or MRSP.
---

# PyNOTES techno-economic analysis

`TEA.TEA([Revenue, TCC, TOC, TMC, TWC], ...)` returns the internal rate of return.
All money is in kUSD or kUSD/year.

- `Revenue`: product kg/h x USD/kg x 8000 / 1000
- `TCC`, `TOC`: from `cost_report(model)` (IDAES), or the same sums in `TAC_cal` (Aspen)
- `TMC`, `TWC`: raw material and waste cost. TAC does not include them; ask the user.

```python
from scipy.optimize import brentq
from Pynotes.TEA import TEA

def irr(price):
    revenue = product_kg_h * price * 8000 / 1000
    return TEA([revenue, TCC, TOC, TMC, TWC], FCI_fact=0.18, Tax_rate=0.35,
               d_ratio=[0.2, 0.32, 0.192, 0.1152, 0.1152, 0.0576],
               Cons_per=2, Proj_life=12, P=0, Nnp=5)

price = brentq(lambda p: irr(p) - 0.15, low, high)   # minimum selling price at 15 % IRR
```

- `Nnp` is the number of fluid-handling units and `P` the number handling solids; they set
  the labour cost. The other numbers above are those of `Examples/TEA/TEA_main.py`.
- `Proj_life` counts from the start of construction, so 12 with `Cons_per=2` is 10 years
  of operation.
- `nan` or `-1.0` means that the money is never earned back: raise `low` until `irr(low)` is a
  number below the target.
- Report the price together with TMC, TWC, CEPCI and the target IRR; it means little
  without them.

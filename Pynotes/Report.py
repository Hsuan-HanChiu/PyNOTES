"""The cost report that Aspen Plus and IDAES share, and the TEA that starts from it.

Aspen_commander.cost_report and Idaes_economics.cost_report both return this dictionary:

    units     {name: type, capital, operating, size, notes, Nnp}
    uncosted  {name: why the totals leave it out}
    errors    {name: why it has no price}; TAC is None if there is any
    TCC       capital cost, kUSD
    TOC       operating cost, kUSD/year
    TAC       TOC + TCC/payback, kUSD/year
    Nnp       pieces of equipment that need operators, for the labour cost in TEA.py
    basis     CEPCI, payback and the other choices behind the numbers

This file needs neither simulator. The costs come from Economics.py, the return from TEA.py.
"""
import math

HOURS = 8000  # per year, as in Economics.py


class ReportError(ValueError):
    """The report or the inputs do not allow a techno-economic analysis."""


def operated(kind, size):
    """How many pieces of equipment of one unit count in Nnp.

    Rule of Turton et al.: compressors, towers, reactors, heaters and exchangers count;
    pumps and vessels do not. A condenser and a reboiler are exchangers.
    """
    if kind == 'column':
        return 1 + (size['condenser_kW'] != 0) + (size['reboiler_kW'] != 0)
    if kind == 'reactor':
        return int(size.get('count', size.get('vessels', 1)))
    if kind == 'compressor':
        return int(size['machines'])
    return {'exchanger': 1, 'utility exchanger': 1, 'vessel': 0, 'pump': 0}[kind]


def finish(report, basis):
    """Add the totals to a report that has units, uncosted and errors."""
    units = report["units"].values()
    report["TCC"] = sum(u["capital"] for u in units)
    report["TOC"] = sum(u["operating"] for u in units)
    report["TAC"] = (None if report["errors"]
                     else round(report["TOC"] + report["TCC"] / basis["payback"], 2))
    report["Nnp"] = sum(u["Nnp"] for u in units)
    report["basis"] = {**basis, "money": "kUSD and kUSD/year"}
    return report


def _yearly(streams, what):
    """kUSD/year of {name: (kg/h, USD/kg)}."""
    total = 0.0
    for name, (flow, price) in streams.items():
        if price is None or not (math.isfinite(flow) and flow >= 0 and math.isfinite(price)):
            raise ReportError(f"{what} '{name}': needs a flow in kg/h and a price in USD/kg, "
                              f"not {(flow, price)}")
        total += flow * price * HOURS / 1000
    return total


def tea(report, products, raw_materials=None, wastes=None, solve_for=None, target_IRR=0.15,
        Nnp=None, P=0, FCI_fact=0.18, Tax_rate=0.35,
        d_ratio=(0.2, 0.32, 0.192, 0.1152, 0.1152, 0.0576), Cons_per=2, Proj_life=12):
    """Return on the plant of a cost report, and the lowest price that reaches a target.

    Args:
        report (Dict): From cost_report, of Aspen Plus or IDAES
        products (Dict): {name: (kg/h, USD/kg)}. The price of one of them can be None
        raw_materials, wastes (Dict): The same; the price is what you pay
        solve_for (String): The product whose lowest price is wanted. Not needed if there
            is one product, or one without a price
        target_IRR (Float): For that price
        Nnp (Int): Replaces the count of the report
        The others are those of TEA.TEA, with the values of Examples/TEA/TEA_main.py

    Returns:
        Dict: IRR at the given prices (None if a price is missing, or if the money is never
        earned back), minimum_price in USD/kg, the yearly sums, and warnings to pass on

    Raises:
        ReportError: A unit has no price, or the inputs do not fit together
    """
    try:
        from .TEA import TEA
    except ImportError: # Run from inside the Pynotes folder
        from TEA import TEA

    if report["TAC"] is None:
        raise ReportError("The cost report has errors: " + "; ".join(
            f"{name}: {reason}" for name, reason in report["errors"].items()))
    if not report["TCC"] > 0:
        raise ReportError("The cost report has no capital cost, so there is no return on it")
    if not products:
        raise ReportError("Give at least one product")
    if not 0 < target_IRR < 10:
        raise ReportError("target_IRR is a fraction, for example 0.15 for 15 %")
    if solve_for is not None and solve_for not in products:
        raise ReportError(f"'{solve_for}' is not one of the products {sorted(products)}")
    unpriced = [name for name, (_, price) in products.items() if price is None]
    if solve_for is None:
        solve_for = unpriced[0] if unpriced else next(iter(products)) if len(products) == 1 else None
    if [name for name in unpriced if name != solve_for]:
        raise ReportError(f"Only one price can be calculated; give the others: {unpriced}")

    warnings = [f"not in the costs: {name} ({reason})"
                for name, reason in report["uncosted"].items()]
    if not raw_materials:
        warnings.append("no raw material cost was given")
    if wastes is None:
        warnings.append("no waste treatment cost was given")
    if Nnp is None:
        Nnp = report["Nnp"]
        warnings.append(f"Nnp = {Nnp} is counted from the priced units")

    TMC = _yearly(raw_materials or {}, "raw material")
    TWC = _yearly(wastes or {}, "waste")

    def irr(revenue):
        value = float(TEA([revenue, report["TCC"], report["TOC"], TMC, TWC], FCI_fact,
                          Tax_rate, list(d_ratio), Cons_per, Proj_life, P, Nnp))
        return value if math.isfinite(value) and value > -1 else None

    result = {"IRR": None, "Revenue": None, "minimum_price": None}
    if not unpriced:
        result["Revenue"] = _yearly(products, "product")
        result["IRR"] = irr(result["Revenue"])
        if result["IRR"] is None:
            warnings.append("at these prices the money is never earned back")
    if solve_for is not None:
        flow = products[solve_for][0]
        if not flow > 0:
            raise ReportError(f"product '{solve_for}' needs a flow above 0 kg/h")
        others = _yearly({n: v for n, v in products.items() if n != solve_for}, "product")
        result["minimum_price"] = _lowest_price(
            lambda price: irr(others + flow * price * HOURS / 1000), target_IRR)
        if result["minimum_price"] == 0:
            warnings.append(f"the other products alone reach the target; '{solve_for}' can be free")
    return {**result, "solve_for": solve_for, "target_IRR": target_IRR,
            "TCC": report["TCC"], "TOC": report["TOC"], "TMC": TMC, "TWC": TWC,
            "basis": {**report["basis"], "Nnp": Nnp, "P": P, "FCI_fact": FCI_fact,
                      "Tax_rate": Tax_rate, "d_ratio": list(d_ratio), "Cons_per": Cons_per,
                      "Proj_life": Proj_life, "hours": HOURS},
            "warnings": warnings}


def _lowest_price(irr, target):
    """Bisection. TEA gives no number for a price that is far too low."""
    def enough(price):
        value = irr(price)
        return value is not None and value >= target

    if enough(0):
        return 0.0
    low, high = 0.0, 1.0
    while not enough(high):
        low, high = high, high * 2
        if high > 1e12:
            raise ReportError(f"No price reaches an IRR of {target}")
    while high - low > 1e-9 * high:
        middle = (low + high) / 2
        low, high = (low, middle) if enough(middle) else (middle, high)
    return high

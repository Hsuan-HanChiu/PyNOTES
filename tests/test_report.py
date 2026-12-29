"""Tests of the shared cost report and the TEA that uses it. Needs neither IDAES nor Aspen.

The price is checked against a discounted cash flow written here on its own, and against
the result printed in Examples/TEA/README.md.
"""
import json
import math
import random

import pytest

from Pynotes import Economics as eco
from Pynotes import Report
from Pynotes.TEA import TEA
from test_aspen_reader import build, column, heater, joined
from test_economics import CEPCI, commander  # noqa: F401

STREAM, BLOCK = r"\Data\Streams", r"\Data\Blocks"
SHEET = r"\Data\Flowsheet\Section\GLOBAL\Input"
KEYS = {"units", "uncosted", "errors", "TCC", "TOC", "TAC", "Nnp", "basis"}
UNIT_KEYS = {"type", "capital", "operating", "size", "notes", "Nnp"}


def flash(Q, Ti=50.0, To=90.0):
    return {**heater("F", Ti, To, Q), rf"{SHEET}\OUTSTRM\F\#1": "L",
            STREAM + r"\FO\Output\VOLFLMX\MIXED": 2.0, STREAM + r"\L\Output\VOLFLMX\MIXED": 0.01}


def plant():
    blocks = {"C": "RadFrac", "H": "Heater", "F": "Flash2", "P": "Pump", "K": "Compr",
              "T": "Decanter", "M": "Mixer"}
    return build(blocks, {
        **column(1.3), **heater("H", 40.0, 100.0, 700.0), **flash(300.0), **heater("P", 30, 30, 0),
        BLOCK + r"\P\Output\BRAKE_POWER": 12.0, STREAM + r"\PO\Output\PRES_OUT\MIXED": 3.0,
        BLOCK + r"\K\Output\WNET": 7000.0})


def test_report_has_the_total_of_TAC_cal(commander):
    aspen = plant()
    report = commander.cost_report(aspen)
    assert set(report) == KEYS and not report["errors"]
    assert all(set(unit) == UNIT_KEYS for unit in report["units"].values())
    assert set(report["units"]) == set("CHFPK") and set(report["uncosted"]) == {"T"}
    assert report["TAC"] == commander.TAC_cal(aspen)
    json.dumps(report)


def test_flash_vessel_and_its_heater_are_one_unit(commander):
    unit = commander.cost_report(build({"F": "Flash2"}, flash(300.0)))["units"]["F"]
    # The liquid, 0.01 m3/s, for 5 minutes in a half-full vessel
    V = 0.01 * 60 * 5 * 2
    vessel = eco.flash(V, (V * 2 / math.pi) ** (1 / 3), 0, 1, CEPCI)
    exchanger = eco.exchanger(50, 90, 300, 0, CEPCI)
    assert unit["capital"] == pytest.approx(vessel[0] + exchanger[0], abs=0.02)
    assert unit["operating"] == pytest.approx(exchanger[1])
    assert {"volume_m3", "duty_kW"} <= set(unit["size"])


def test_equipment_that_needs_operators(commander):
    units = commander.cost_report(plant())["units"]
    # Tower, condenser and reboiler; one exchanger each; 7000 kW is three machines; no pump
    assert {n: u["Nnp"] for n, u in units.items()} == {"C": 3, "H": 1, "F": 1, "K": 3, "P": 0}
    assert commander.cost_report(plant())["Nnp"] == 8


def test_options_reach_the_totals(commander):
    base = commander.cost_report(plant())
    other = commander.cost_report(plant(), CEPCI=2 * CEPCI, payback=5)
    assert other["TCC"] == pytest.approx(2 * base["TCC"], abs=0.1)
    assert other["TAC"] == pytest.approx(other["TOC"] + other["TCC"] / 5, abs=0.01)
    assert other["basis"]["CEPCI"] == 2 * CEPCI


@pytest.mark.parametrize("blocks, values, name, text", [
    ({"H": "Heater"}, heater("H", 20, 260, 500.0), "H", "temperature cross"),
    ({"H": "Heater"}, heater("H", 0, -60, -500.0), "H", "no utility"),
    ({"F": "Flash2"}, flash(300.0, 50, 300), "F", "no utility"),
    ({"C": "RadFrac"}, column(1.3, BOTTOM_TEMP=280.0), "C", "no utility"),
    ({"K": "Compr"}, {BLOCK + r"\K\Output\WNET": -50.0}, "K", "turbine"),
    ({"H": "Heater"}, {}, "flowsheet", "does not exist"),
])
def test_no_price_is_an_error_not_a_number(commander, blocks, values, name, text):
    report = commander.cost_report(build(blocks, values))
    assert text in report["errors"][name]
    assert report["TAC"] is None and name not in report["units"]
    with pytest.raises(Report.ReportError, match=text):
        Report.tea(report, {"A": (100, None)})


def test_cross_between_process_streams_is_an_error(commander):
    values = {**heater("A", 100, 60, -500.0), **heater("B", 70, 120, 500.0)}
    report = commander.cost_report(build({"A": "Heater", "B": "Heater"}, values, joined("A", "B")))
    assert "temperature cross" in report["errors"]["A+B"]


# -- TEA -------------------------------------------------------------------------
def costs(TCC, TOC, Nnp=5, **more):
    report = {"units": {"X": {"capital": TCC, "operating": TOC, "Nnp": Nnp}},
              "uncosted": {}, "errors": {}, **more}
    return Report.finish(report, {"payback": 3})


def exact_price(flow, target, TCC, TOC, TMC, TWC, Nnp):
    """Discounted cash flow, solved for the price. It is linear, so no search is needed."""
    FCI = 1.68 * TCC
    labour = 50 * round(4.5 * math.sqrt(6.29 + 0.23 * Nnp))
    made = 0.18 * FCI + 2.76 * labour + 1.23 * (TOC + TMC + TWC)
    spent = 0.02 * FCI + sum(FCI / 2 / (1 + target) ** year for year in (1, 2))
    relief = (0.2, 0.32, 0.192, 0.1152, 0.1152, 0.0576)
    saved = sum(0.35 * part * FCI / (1 + target) ** (3 + i) for i, part in enumerate(relief))
    years = sum(1 / (1 + target) ** year for year in range(3, 13))
    revenue = made + (spent - saved) / years / 0.65
    return revenue * 1000 / 8000 / flow


def test_example_of_the_TEA_folder():
    report = costs(220.55, 2.45373105)
    result = Report.tea(report, {"HPA": (28.04, None)}, Nnp=50)
    assert result["minimum_price"] == pytest.approx(12.435, abs=0.001)
    assert result["IRR"] is None and result["solve_for"] == "HPA"


def test_price_against_an_independent_cash_flow():
    rng = random.Random()
    for _ in range(60):
        TCC, TOC = 10 ** rng.uniform(2, 5), 10 ** rng.uniform(0, 4)
        flow, target, Nnp = 10 ** rng.uniform(0, 4), rng.uniform(0.05, 0.4), rng.randint(1, 60)
        feed, waste = (flow * 1.2, rng.uniform(0, 2)), (flow * 0.2, rng.uniform(0, 0.1))
        result = Report.tea(costs(TCC, TOC, Nnp), {"A": (flow, None)}, {"F": feed}, {"W": waste},
                            target_IRR=target)
        TMC, TWC = (a * b * 8 for a, b in (feed, waste))
        assert (result["TMC"], result["TWC"]) == pytest.approx((TMC, TWC))
        # TEA.TEA rounds the return to 4 digits
        low, high = (exact_price(flow, target + d, TCC, TOC, TMC, TWC, Nnp) for d in (-1e-4, 1e-4))
        assert low <= result["minimum_price"] <= high, (TCC, TOC, flow, target, Nnp)


def test_return_at_the_given_prices():
    report = costs(1000, 100)
    result = Report.tea(report, {"A": (100, 3.0), "B": (50, 1.0)}, {"F": (150, 0.4)}, {})
    revenue, feed = 8 * (300 + 50), 8 * 60
    assert result["Revenue"] == pytest.approx(revenue) and result["minimum_price"] is None
    assert result["IRR"] == TEA([revenue, 1000, 100, feed, 0], 0.18, 0.35,
                                [0.2, 0.32, 0.192, 0.1152, 0.1152, 0.0576], 2, 12, 0, 5)
    # At the lowest price of A, the return is the target
    price = Report.tea(report, {"A": (100, None), "B": (50, 1.0)}, {"F": (150, 0.4)}, {})
    again = Report.tea(report, {"A": (100, price["minimum_price"]), "B": (50, 1.0)},
                       {"F": (150, 0.4)}, {})
    assert again["IRR"] == pytest.approx(0.15, abs=1e-4)


def test_what_is_missing_is_said():
    report = costs(1000, 100, uncosted={"DEC": "no cost correlation for Decanter"})
    result = Report.tea(report, {"A": (1, 0.01)})
    said = " ".join(result["warnings"])
    assert result["IRR"] is None
    for text in ("DEC", "raw material", "waste", "Nnp = 5", "never earned back"):
        assert text in said
    json.dumps(result)


def test_free_product():
    result = Report.tea(costs(1000, 100), {"A": (1, None), "B": (1000, 50.0)})
    assert result["minimum_price"] == 0


@pytest.mark.parametrize("inputs, text", [
    ({"products": {}}, "at least one"),
    ({"products": {"A": (1, None), "B": (1, None)}}, "Only one price"),
    ({"products": {"A": (1, 1)}, "solve_for": "Z"}, "not one of"),
    ({"products": {"A": (0, None)}}, "above 0"),
    ({"products": {"A": (1, 1)}, "raw_materials": {"F": (1, None)}}, "'F'"),
    ({"products": {"A": (1, 1)}, "target_IRR": 15}, "fraction"),
])
def test_wrong_inputs_are_explained(inputs, text):
    with pytest.raises(Report.ReportError, match=text):
        Report.tea(costs(1000, 100), **inputs)


def test_no_capital_no_return():
    with pytest.raises(Report.ReportError, match="no capital"):
        Report.tea(costs(0, 100), {"A": (1, None)})

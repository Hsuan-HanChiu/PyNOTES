"""Tests of the units and the reading of Aspen Plus files. Needs neither IDAES nor Aspen.

As in test_economics.py, a stand-in answers for Aspen Plus. Here it converts units too, so
that a file in English units can be tried. Its unit numbers are written down again here and
are not taken from Units.py, but only Units.check_units on a real file can confirm them.
"""
import math
import random

import pytest

from Pynotes import Economics as eco
from Pynotes import Units as units
from test_economics import CEPCI, FakeAspen, Node, commander, exchanger_price  # noqa: F401

BLOCK, STREAM = r"\Data\Blocks", r"\Data\Streams"
SHEET = r"\Data\Flowsheet\Section\GLOBAL\Input"
FROM_SI = {
    (22, 4): lambda K: K - 273.15, (22, 1): lambda K: K,
    (20, 15): lambda Pa: Pa / 1e5 - 1.01325, (20, 1): lambda Pa: Pa,
    (13, 14): lambda W: W / 1000, (13, 1): lambda W: W,
    (12, 1): lambda flow: flow, (12, 7): lambda flow: flow * 3600,
    (17, 1): lambda metre: metre,
}


class SI(Node):
    """A quantity known in SI; .value is the number shown in the units of the file."""
    def __init__(self, si, shown=None):
        super().__init__(si if shown is None else shown)
        self.si = si

    def ValueForUnit(self, *unit):
        return FROM_SI[unit](self.si)


def build(blocks, values, children=(), disabled=()):
    aspen = FakeAspen(blocks, {})
    for path, value in values.items():
        aspen.nodes[path] = value if isinstance(value, Node) else Node(value)
    for path, items in dict(children).items():
        aspen.nodes[path] = Node(children=items)
    for item in aspen.nodes[BLOCK].Elements:
        if item.name in disabled:
            item.AttributeValue = lambda n, kind=item.kind: kind if n == 6 else 4096 + 1
    return aspen


def column(diameter, **changes):
    values = {"NSTAGE": 24, "TOP_TEMP": 82.0, "BOTTOM_TEMP": 110.0,
              "COND_DUTY": -1500.0, "REB_DUTY": 1600.0, r"B_PRES\1": 0.0, **changes}
    nodes = {rf"{BLOCK}\C\{'Input' if k == 'NSTAGE' else 'Output'}\{k}": v
             for k, v in values.items() if v is not None}
    if diameter is not None:
        nodes[BLOCK + r"\C\Subobjects\Column Internals\INT-1\Subobjects\Sections\CS-1"
              r"\Input\CA_DIAM\INT-1\CS-1"] = diameter
    return nodes


def heater(name, Ti, To, Q, vapour=(0, 0)):
    return {
        rf"{SHEET}\INSTRM\{name}\#0": name + "I", rf"{SHEET}\OUTSTRM\{name}\#0": name + "O",
        rf"{STREAM}\{name}I\Output\TEMP_OUT\MIXED": Ti,
        rf"{STREAM}\{name}O\Output\TEMP_OUT\MIXED": To,
        rf"{STREAM}\{name}I\Output\VFRAC_OUT\MIXED": vapour[0],
        rf"{STREAM}\{name}O\Output\VFRAC_OUT\MIXED": vapour[1],
        rf"{BLOCK}\{name}\Output\QCALC": Q, rf"{BLOCK}\{name}\Output\B_PRES": 0.0}


def joined(*names, stream="Q1"):
    return {rf"{BLOCK}\{n}\Connections": [Node("F(IN)", n + "I"), Node("P(OUT)", n + "O"),
                                          Node("HS(OUT)", stream)] for n in names}


def test_column_diameter_does_not_depend_on_the_units_of_the_file(commander):
    metric = commander.TAC_cal(build({"C": "RadFrac"}, column(SI(1.3))))
    english = commander.TAC_cal(build({"C": "RadFrac"}, column(SI(1.3, shown=1.3 / 0.3048))))
    assert metric == english
    capital, operating = eco.column(1.3, 24, 82, 110, -1500, 1600, 0, CEPCI)
    assert metric == pytest.approx(operating + capital / 3, abs=0.02)


def test_diameter_under_other_names_and_default(commander, caplog):
    expected = commander.TAC_cal(build({"C": "RadFrac"}, column(SI(1.3))))
    root = BLOCK + r"\C\Subobjects"
    own = root + r"\Column Internals\MINE\Subobjects\Sections"
    aspen = build({"C": "RadFrac"}, {
        **column(None), own + r"\TOP\Input\CA_DIAM\MINE\TOP": SI(1.3)}, {
        root + r"\Column Internals": [Node(name="MINE")], own: [Node(name="TOP")]})
    assert commander.TAC_cal(aspen) == expected
    aspen = build({"C": "RadFrac"}, {
        **column(None), root + r"\Tray Sizing\1\Output\DIAM4\1": SI(1.3)}, {
        root + r"\Tray Sizing": [Node(name="1")]})
    assert commander.TAC_cal(aspen) == expected
    assert not caplog.records
    commander._reported.clear()
    assert commander.TAC_cal(build({"C": "RadFrac"}, column(None))) != expected
    assert "0.68 m is used" in caplog.text


def test_column_without_condenser_or_reboiler(commander):
    tower = eco.column(1.3, 24, 82, 110, 0, 0, 0, CEPCI)[0]
    reboiler = exchanger_price(1600 / 0.568 / (160 - 110))
    tac = commander.TAC_cal(build({"C": "RadFrac"}, column(SI(1.3), COND_DUTY=None)))
    assert tac == pytest.approx(28.8 * 1600 * 4.54 / 1000 + (tower + reboiler) / 3, abs=0.02)
    # No reboiler: no steam to pay, also above the hottest steam
    hot = column(SI(1.3), COND_DUTY=None, REB_DUTY=None, BOTTOM_TEMP=300.0)
    assert commander.TAC_cal(build({"C": "RadFrac"}, hot)) == pytest.approx(tower / 3, abs=0.02)


def test_empty_result_names_block_and_path(commander):
    for name in ("REB_DUTY", "TOP_TEMP"):
        aspen = build({"C": "RadFrac"}, column(SI(1.3), **{name: Node(None)}))
        with pytest.raises(units.ReadError, match=f"'C'.*{name}"):
            commander.TAC_cal(aspen)


def test_deactivated_block_is_left_out(commander, caplog):
    commander._reported.clear()
    alone = commander.TAC_cal(build({"C": "RadFrac"}, column(SI(1.3))))
    both = build({"C": "RadFrac", "OFF": "Heater"}, column(SI(1.3)), disabled=["OFF"])
    assert commander.TAC_cal(both) == alone
    assert "'OFF'" in caplog.text and "deactivated" in caplog.text


@pytest.mark.parametrize("hot, cold, U", [
    ((0, 0), (0, 0), 0.57), ((1, 1), (1, 1), 0.17), ((1, 1), (0, 0), 0.57),
    ((1, 0), (0, 0), 0.85), ((1, 1), (0, 0.4), 0.28), ((1, 0), (0, 1), 0.57),
])
@pytest.mark.parametrize("order", [("H", "K"), ("K", "H")])
def test_heaters_joined_by_a_heat_stream_are_one_exchanger(commander, hot, cold, U, order):
    values = {**heater("H", 150.0, 90.0, -1000.0, hot), **heater("K", 40.0, 100.0, 1000.0, cold)}
    aspen = build({n: "Heater" for n in order}, values, joined("H", "K"))
    assert commander.TAC_cal(aspen) == pytest.approx(exchanger_price(1000 / U / 50) / 3, abs=0.02)


def test_heaters_that_are_not_a_pair_are_priced_with_utilities(commander, caplog):
    def tac(cold_duty, connections):
        values = {**heater("H", 150.0, 90.0, -1000.0), **heater("K", 40.0, 100.0, cold_duty)}
        commander._reported.clear()
        caplog.clear()
        return commander.TAC_cal(build({"H": "Heater", "K": "Heater"}, values, connections))

    def utilities(cold_duty):
        prices = [eco.exchanger(150, 90, -1000, 0, CEPCI),
                  eco.exchanger(40, 100, cold_duty, 0, CEPCI)]
        return pytest.approx(sum(op + cap / 3 for cap, op in prices), abs=0.02)

    assert tac(1000.0, {}) == utilities(1000)
    assert not caplog.records
    assert tac(700.0, joined("H", "K")) == utilities(700)          # other duties
    assert "heat stream" in caplog.text
    apart = {**joined("H", stream="Q1"), **joined("K", stream="Q2")}
    assert tac(1000.0, apart) == utilities(1000)


def test_temperature_cross_is_penalized(commander):
    values = {**heater("H", 150.0, 90.0, -1000.0), **heater("K", 95.0, 120.0, 1000.0)}
    aspen = build({"H": "Heater", "K": "Heater"}, values, joined("H", "K"))
    assert commander.TAC_cal(aspen) >= 1e8


def test_heater_without_duty_costs_nothing(commander):
    assert commander.TAC_cal(build({"H": "Heater"}, heater("H", 80.0, 80.0, 0.0))) == 0
    boiling = commander.TAC_cal(build({"H": "Heater"}, heater("H", 80.0, 80.0, 500.0)))
    price = exchanger_price(500 / 0.568 / 40) / 3 + 500 * 28.8 * 4.11 / 1000
    assert boiling == pytest.approx(price, abs=0.05)


def stream_file():
    rng = random.Random()
    K, Pa, flow, W = (rng.uniform(*r) for r in ((250, 500), (1e4, 1e6), (1e-3, 1), (-1e6, 1e6)))
    out = STREAM + r"\S\Output"
    return build({"H": "Heater"}, {
        out + r"\TEMP_OUT\MIXED": SI(K), out + r"\PRES_OUT\MIXED": SI(Pa),
        out + r"\VOLFLMX\MIXED": SI(flow), BLOCK + r"\H\Output\QCALC": SI(W)},
        {STREAM: [Node(name="S")]})


def test_check_units(capsys, monkeypatch):
    assert units.check_units(stream_file())
    assert "WRONG" not in capsys.readouterr().out
    monkeypatch.setitem(FROM_SI, (20, 15), lambda Pa: Pa / 1e5)    # bar instead of barg
    assert not units.check_units(stream_file())
    assert "WRONG pressure" in capsys.readouterr().out

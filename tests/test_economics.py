"""Tests of Economics.py and the Aspen Plus cost path. Needs neither IDAES nor Aspen.

FakeAspen answers the same Tree.FindNode calls as Aspen Plus with numbers given here.
It checks the Python side only; it cannot show that a real Aspen file has these nodes.
"""
import importlib
import math
import os
import random
import sys
import types

import pytest

from Pynotes import Economics as eco

CEPCI = 821.1


def exchanger_price(area, barg=0.0):
    """Turton et al., Appendix A, fixed tube sheet above 10 m2, double pipe below; kUSD."""
    k = (4.3247, -0.3030, 0.1634) if area > 10 else (3.3444, 0.2745, -0.0472)
    x = math.log10(area)
    fp = 1.0
    if barg >= 5:
        p = math.log10(barg)
        fp = 10 ** (0.03881 - 0.11272 * p + 0.08183 * p * p)
    return 10 ** (k[0] + k[1] * x + k[2] * x * x) * (1.63 + 1.66 * fp) / 1000 * CEPCI / 397


# Outlet range, then the temperature differences at the two ends
COOLING = [
    ((47, 130), lambda i, o: (i - 40, o - 30)),
    ((16, 47), lambda i, o: (i - 15, o - 5)),
    ((-17, 16), lambda i, o: (i + 19, o + 20)),
    ((-46, -17), lambda i, o: (i + 48, o + 49)),
    ((130, 170), lambda i, o: (o - 120, o - 120)),
    ((170, 194), lambda i, o: (o - 160, o - 160)),
    ((194, 264), lambda i, o: (o - 184, o - 184)),
]


@pytest.mark.parametrize("limits, ends", COOLING)
def test_cooler_capital(limits, ends):
    rng = random.Random()
    for _ in range(50):
        To = rng.uniform(*limits)
        Ti = To + rng.uniform(1, 9)
        Q, P = -rng.uniform(5, 5000), rng.uniform(0, 30)
        a, b = ends(Ti, To)
        lmtd = a if a == b else (a - b) / math.log(a / b)
        area = -Q / 0.852 / lmtd
        capital = eco.exchanger(Ti, To, Q, P, CEPCI)[0]
        assert capital == pytest.approx(exchanger_price(area, P), abs=0.01), (Ti, To, Q, P)


@pytest.mark.parametrize("duty", [20, 500, 5000, 50000])
def test_condenser_is_priced_by_its_own_area(duty):
    D, trays, Tt = 1.3, 24, 82.0
    without = eco.column(D, trays, Tt, 110, 0, 0, 0, CEPCI)[0]
    price = eco.column(D, trays, Tt, 110, -duty, 0, 0, CEPCI)[0] - without
    a, b = Tt - 40, Tt - 30
    area = duty / 0.852 / ((a - b) / math.log(a / b))
    assert price == pytest.approx(exchanger_price(area), abs=0.02)


class Node:
    def __init__(self, value=None, name="", kind=None, children=()):
        self.value = self.Value = value
        self.name, self.kind, self.Elements = name, kind, children

    def ValueForUnit(self, *_):
        return self.value

    def AttributeValue(self, number):
        return self.kind if number == 6 else None


class FakeAspen:
    def __init__(self, blocks, values):
        self.nodes = {k: Node(v) for k, v in values.items()}
        self.nodes[r"\Data\Blocks"] = Node(
            children=[Node(name=n, kind=k) for n, k in blocks.items()])
        self.Tree = self.Application = self
        self.Application.Tree = self

    def FindNode(self, path):
        return self.nodes.get(path)


@pytest.fixture
def commander(monkeypatch):
    client = types.ModuleType("win32com.client")
    package = types.ModuleType("win32com")
    package.client = client
    monkeypatch.setitem(sys.modules, "win32com", package)
    monkeypatch.setitem(sys.modules, "win32com.client", client)
    monkeypatch.syspath_prepend(os.path.dirname(eco.__file__))
    return importlib.import_module("Pynotes.Aspen_commander")


def test_aspen_tac_with_cooler_and_column(commander):
    flow = r"\Data\Flowsheet\Section\GLOBAL\Input"
    aspen = FakeAspen({"COOL": "Heater", "DIST": "RadFrac"}, {
        flow + r"\INSTRM\COOL\#0": "S1", flow + r"\OUTSTRM\COOL\#0": "S2",
        r"\Data\Streams\S1\Output\TEMP_OUT\MIXED": 100.0,
        r"\Data\Streams\S2\Output\TEMP_OUT\MIXED": 60.0,
        r"\Data\Blocks\COOL\Output\QCALC": -500.0,
        r"\Data\Blocks\COOL\Output\B_PRES": 0.0,
        r"\Data\Blocks\DIST\Subobjects\Column Internals\INT-1\Subobjects\Sections"
        r"\CS-1\Input\CA_DIAM\INT-1\CS-1": 1.3,
        r"\Data\Blocks\DIST\Input\NSTAGE": 24,
        r"\Data\Blocks\DIST\Output\TOP_TEMP": 82.0,
        r"\Data\Blocks\DIST\Output\BOTTOM_TEMP": 110.0,
        r"\Data\Blocks\DIST\Output\COND_DUTY": -1500.0,
        r"\Data\Blocks\DIST\Output\REB_DUTY": 1600.0,
        r"\Data\Blocks\DIST\Output\B_PRES\1": 0.0,
    })
    tower = eco.column(1.3, 24, 82, 110, 0, 0, 0, CEPCI)[0]
    cooler = 500 / 0.852 / (30 / math.log(60 / 30))
    condenser = 1500 / 0.852 / (10 / math.log(52 / 42))
    reboiler = 1600 / 0.568 / (160 - 110)
    capital = tower + sum(map(exchanger_price, (cooler, condenser, reboiler)))
    # kW -> GJ/year at 8000 h, then USD/GJ: cooling water 0.378, LP steam 4.54
    operating = 28.8 * (500 * 0.378 + 1500 * 0.378 + 1600 * 4.54) / 1000
    assert commander.TAC_cal(aspen) == pytest.approx(operating + capital / 3, abs=0.05)

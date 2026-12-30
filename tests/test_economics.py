"""Tests of Economics.py and the Aspen Plus cost path. Needs neither IDAES nor Aspen.

FakeAspen answers the same Tree.FindNode calls as Aspen Plus with numbers given here.
It checks the Python side only; it cannot show that a real Aspen file has these nodes.
"""
import importlib
import math
import os
import random
import runpy
import subprocess
import sys
import types

import numpy as np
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


def test_compressor_price_has_no_jump_and_none_without_work():
    assert eco.compressor(0, CEPCI) == eco.compressor(1e-14, CEPCI) == [0, 0]
    assert eco.compressor(449, CEPCI)[0] == pytest.approx(eco.compressor(451, CEPCI)[0], rel=0.01)
    prices = [eco.compressor(kW, CEPCI)[0] for kW in range(18, 2999, 5)]
    assert prices == sorted(prices)


def test_thin_column_is_priced_as_the_smallest_tray():
    def price(D):
        return eco.column(D, 10, 60, 100, 0, 0, 0, CEPCI)[0]

    assert price(0.05) == price(0.1) == price(0.3)
    assert price(0.31) != price(0.3)


def test_cooling_colder_than_propylene_is_a_penalty():
    for To in (-47, -60, -150):
        capital, operating = eco.exchanger(To + 20, To, -500, 0, CEPCI)
        assert math.isfinite(capital) and operating == 10**8


def test_heating_hotter_than_steam_is_a_penalty():
    rng = random.Random()
    for _ in range(200):
        Ti, To, Q = rng.uniform(0, 300), rng.uniform(0, 300), rng.uniform(1, 5000)
        steam = 254 if To > 174 else 184 if To > 150 else 160 if To > 110 else 120
        capital, operating = eco.exchanger(Ti, To, Q, 0, CEPCI)
        assert math.isfinite(capital)
        assert (operating == 10**8) == (max(Ti, To) >= steam), (Ti, To, Q)
        if max(Ti, To) < steam:
            area = Q / 0.568 / ((To - Ti) / math.log((steam - Ti) / (steam - To)))
            # Below 1 m2 the price is outside the correlation, but still a number
            assert capital == pytest.approx(exchanger_price(area), abs=0.01, rel=1e-6)


def test_optimization_goes_on_past_a_heater_that_is_too_hot(commander):
    from test_aspen_reader import build, heater

    aspen = build({"H": "Heater"}, heater("H", 20, 260, 500.0))
    assert 10**8 <= commander.TAC_cal(aspen) < 1.1 * 10**8


class Node:
    def __init__(self, value=None, name="", kind=None, children=()):
        self.value = self.Value = value
        self.name, self.kind, self.Elements = name, kind, children

    def ValueForUnit(self, *_):
        return self.value

    def AttributeValue(self, number):
        return self.kind if number == 6 else 1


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


@pytest.mark.parametrize("Ti, To, price", [
    (30, 90, 4.11), (80, 130, 4.54), (80, 160, 4.77), (80, 200, 5.66),
    (90, 60, 0.378), (45, 30, 4.43), (10, 0, 7.89), (-20, -30, 13.11),
])
def test_same_utility_price_in_exchanger_and_column(Ti, To, price):
    """Prices of Table 2 in doi:10.1016/j.jtice.2023.105340; NH3 is not in the table."""
    Q = 1000 if To > Ti else -1000
    yearly = pytest.approx(1000 * 28.8 * price / 1000, abs=0.01)
    assert eco.exchanger(Ti, To, Q, 0, CEPCI)[1] == yearly
    if Q > 0:
        assert eco.column(1, 20, 82, To, 0, Q, 0, CEPCI)[1] == yearly
    else:
        assert eco.column(1, 20, To, 100, Q, 0, 0, CEPCI)[1] == yearly


def test_compressor_takes_kW():
    for kW, machines in ((10, 1), (100, 1), (2000, 1), (7000, 3)):
        size = max(kW / machines, 18)
        x = math.log10(size)
        k = (2.2897, 1.3604, -0.1027)
        price = machines * 10 ** (k[0] + k[1] * x + k[2] * x * x) * 2.7 / 1000 * CEPCI / 397
        capital, operating = eco.compressor(kW, CEPCI)
        assert capital == pytest.approx(price, abs=0.01)
        assert operating == pytest.approx(kW * 28.8 * 16.9 / 1000, abs=0.01)


def test_pump_by_hand():
    # 50 kW, 40 barg, cast steel (1.6)
    x, p = math.log10(50), math.log10(40)
    price = 10 ** (3.3892 + 0.0536 * x + 0.1538 * x * x)
    fp = 10 ** (-0.3935 + 0.3957 * p - 0.00226 * p * p)
    capital, operating = eco.pump(50, 40, CEPCI)
    assert capital == pytest.approx(price * (1.89 + 1.35 * 1.6 * fp) / 1000 * CEPCI / 397, abs=0.01)
    assert operating == pytest.approx(50 * 28.8 * 16.9 / 1000, abs=0.01)


# Utility price in USD/GJ for a reactor at one temperature; steam made is worth
# its price minus the boiler feed water
@pytest.mark.parametrize("T, Q, price", [
    (-30, -100, 13.11), (0, -100, 7.89), (30, -100, 4.43), (40, -100, 4.43),
    (60, -100, 0.378), (120, -100, 0.378),
    (150, -100, -(4.11 - 1.523 / 2203.04 * 1000)),
    (180, -100, -(4.54 - 1.523 / 2081.86 * 1000)),
    (80, 100, 4.11), (130, 100, 4.54), (160, 100, 4.77), (200, 100, 5.66),
])
@pytest.mark.parametrize("kind", ["CSTR", "BATCH"])
def test_reactor_utilities(T, Q, price, kind):
    capital, operating = eco.reactor(5, 1, T, T, 0, Q, 1, kind, CEPCI)
    assert operating == pytest.approx(abs(Q) * 28.8 * price / 1000, abs=0.01)
    assert math.isfinite(capital) and capital > 0


def test_reactor_without_utility_is_penalized():
    for T, Q in ((300, 100), (-60, -100)):
        assert eco.reactor(5, 1, T, T, 0, Q, 1, "CSTR", CEPCI)[1] >= 1e8


BLOCK, STREAM = r"\Data\Blocks", r"\Data\Streams"
SHEET = r"\Data\Flowsheet\Section\GLOBAL\Input"


def test_aspen_tac_contains_flash_duty_pump_and_reactors(commander, caplog):
    values = {}
    for name in ("FL", "PU", "PF", "BA"):
        values[rf"{SHEET}\INSTRM\{name}\#0"] = name + "I"
        values[rf"{SHEET}\OUTSTRM\{name}\#0"] = name + "O"
    values.update({
        rf"{SHEET}\OUTSTRM\FL\#1": "FLL",
        rf"{STREAM}\FLO\Output\VOLFLMX\MIXED": 1.0,
        rf"{STREAM}\FLL\Output\VOLFLMX\MIXED": 0.002,
        rf"{STREAM}\FLI\Output\TEMP_OUT\MIXED": 95.0,
        rf"{STREAM}\FLO\Output\TEMP_OUT\MIXED": 95.0,   # isothermal
        rf"{BLOCK}\FL\Output\B_PRES": 0.0, rf"{BLOCK}\FL\Output\QCALC": 300.0,
        rf"{BLOCK}\PU\Output\BRAKE_POWER": 50.0, rf"{STREAM}\PUO\Output\PRES_OUT\MIXED": 40.0,
        rf"{SHEET}\BLKTYPE\PF": "RPLUG", rf"{SHEET}\BLKTYPE\BA": "RBATCH",
        rf"{BLOCK}\PF\Input\LENGTH": 5.0, rf"{BLOCK}\PF\Input\DIAM": 0.05,
        rf"{BLOCK}\PF\Input\NTUBE": 1000, rf"{BLOCK}\PF\Output\B_PRES\MIXED\1": 2.0,
        rf"{BLOCK}\PF\Output\QCALC": -100.0,
        rf"{STREAM}\PFI\Output\TEMP_OUT\MIXED": 90.0,
        rf"{STREAM}\PFO\Output\TEMP_OUT\MIXED": 80.0,
        rf"{STREAM}\BAO\Output\VOLFLMX\MIXED": 0.001,
        rf"{STREAM}\BAI\Output\TEMP_OUT\MIXED": 60.0,
        rf"{STREAM}\BAO\Output\TEMP_OUT\MIXED": 60.0,
        rf"{BLOCK}\BA\Output\QCALC": -50.0, rf"{BLOCK}\BA\Output\B_PRES": 0.0,
    })
    blocks = {"FL": "Flash2", "PU": "Pump", "PF": "RPlug", "BA": "RBatch",
              "MX": "Mixer", "SX": "Extract"}

    volume = 0.002 * 60 * 5 * 2
    vessel = eco.flash(volume, (volume * 2 / math.pi) ** (1 / 3), 0, 1, CEPCI)[0]
    flash = vessel + exchanger_price(300 / 0.568 / (120 - 95))
    pump = eco.pump(50, 40, CEPCI)[0]
    tubes = math.pi / 4 * 0.05**2 * 5 * 1000 * 2         # getvar_reactor doubles it
    plug = eco.reactor(tubes, 0.05, 90, 80, 2, -100, 1, "PFR", CEPCI)[0]
    operating = 28.8 * (300 * 4.11 + 50 * 16.9 + 100 * 0.378) / 1000
    without_batch = operating + (flash + pump + plug) / 3

    commander._reported.clear()
    aspen = FakeAspen(blocks, values)
    assert commander.TAC_cal(aspen) == pytest.approx(without_batch, abs=0.1)
    assert "'BA'" in caplog.text and "'SX'" in caplog.text
    assert "'MX'" not in caplog.text and "'PU'" not in caplog.text
    messages = len(caplog.records)
    commander.TAC_cal(aspen)
    assert len(caplog.records) == messages               # said once, not at every run

    batch = 0.001 * 3600 * 2 / 0.8
    price = eco.reactor(batch, (batch * 2 / math.pi) ** (1 / 3), 60, 60, 0, -50, 1,
                        "BATCH", CEPCI)
    with_batch = commander.TAC_cal(aspen, batch={"BA": (2, 0.8)})
    assert with_batch == pytest.approx(without_batch + price[1] + price[0] / 3, abs=0.1)


def test_aspen_example_runs_and_closes_aspen(commander, monkeypatch, tmp_path):
    """main4simu.py from start to end, on a column whose duty follows the reflux ratio."""
    opened, closed, saved = [], [], []
    dist = BLOCK + r"\DIST"

    class Column(FakeAspen):
        def __init__(self):
            super().__init__({"DIST": "RadFrac"}, {
                dist + r"\Input\NSTAGE": 0, dist + r"\Input\FEED_STAGE\INPUT": 0,
                dist + r"\Input\BASIS_D": 0, dist + r"\Input\BASIS_RR": 0,
                dist: None, r"\Data\Results Summary\Run-Status": None,
                dist + r"\Output\TOP_TEMP": 82.0, dist + r"\Output\BOTTOM_TEMP": 110.0,
                dist + r"\Output\COND_DUTY": 0.0, dist + r"\Output\REB_DUTY": 0.0,
                dist + r"\Output\B_PRES\1": 0.0})
            self.Engine = self
            opened.append(self)

        def InitFromFile2(self, path):
            pass

        def Run2(self):
            get = self.nodes
            duty = get[dist + r"\Input\BASIS_D"].value * (1 + get[dist + r"\Input\BASIS_RR"].value)
            get[dist + r"\Output\COND_DUTY"].value = -10 * duty
            get[dist + r"\Output\REB_DUTY"].value = 10 * duty

        def close(self):
            closed.append(self)

        def quit(self):
            pass

        def saveas(self, path):
            saved.append(path)

    monkeypatch.setattr(commander.win32, "Dispatch", lambda name: Column(), raising=False)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.chdir(tmp_path)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    done = runpy.run_path(os.path.join(
        root, "Examples", "Simulator-oriented optimization", "main4simu.py"))
    assert len(opened) > 40 and len(opened) == len(closed)
    assert len(done["params"]) == 4 and len(saved) == 1
    # Less distillate and reflux is always cheaper here
    assert done["score"] < 1e6 and done["params"][2] < 60


def test_expected_improvement_against_sampling():
    from Pynotes.Bayesian import GaussianProcess, expected_improvement, rbf_kernel

    X = np.array([[0.0], [2.0]])
    model = GaussianProcess(rbf_kernel)
    model.fit(X, np.array([[0.5], [-0.2]]))
    rng = np.random.default_rng()
    for x in (0.7, 1.4, 3.0):
        mean, variance = (float(v[0, 0]) for v in model.predict([[x]]))
        samples = rng.normal(mean, math.sqrt(variance), 400000)
        expected = np.maximum(-0.2 - 0.1 - samples, 0).mean()
        got = expected_improvement([[x]], X, model, 0.1)[0, 0]
        assert got == pytest.approx(expected, abs=0.005)


def test_nsga2_mutates_each_variable_on_its_own(monkeypatch):
    from Pynotes import NSGA2

    monkeypatch.setattr(NSGA2, "objective_functions", lambda x: [0, 0], raising=False)
    parent = NSGA2.Individual(np.zeros(3))
    for child in NSGA2.crossover_and_mutation([parent], 20, 1.1, [1] * 3, [-1] * 3, [6] * 3):
        assert len(set(child.x)) == 3


def test_fuzzy_script(tmp_path):
    folder = os.path.dirname(eco.__file__)
    done = subprocess.run([sys.executable, os.path.join(folder, "Fuzzy.py")], cwd=tmp_path,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    satisfaction = float(done.stdout.rsplit("satisfication ", 1)[1].split("%")[0])
    # A fine grid over the same two objectives gives 93.8 %; estimated ranges shift it
    assert 70 < satisfaction <= 100

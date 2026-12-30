"""Tests of the case files: Case.py, Idaes_case.py, Design.py and Aspen_case.py.

The IDAES results are compared with calculations written here from the textbook equations:
Raoult's law or the Peng-Robinson equation, stage balances, LMTD, reactor design equations.
Only the results in the units of the case file are used. The case files have random numbers
with a fixed seed. Component data are compared with handbook values.

Nothing here runs Aspen Plus: a stand-in checks the steps of verify(), and the input files are
only checked as text.
"""
import copy
import json
import math
import os
import random
import types

import pytest

from Pynotes import Aspen_case, Case, Design

R = 8.314462618
BT = ["benzene", "toluene"]
EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "Examples", "Case files")


def case_of(block, components=BT, feed=None, method="IDEAL", **sections):
    feed = feed or {"TEMP": 95, "PRES": 1.2, "MOLE-FLOW": 100,
                    "MOLE-FRAC": dict(zip(components, [0.5, 0.5]))}
    return {"COMPONENTS": components, "PROPERTIES": method, "STREAMS": {"F": feed},
            "BLOCKS": {"B1": block}, **sections}


def column(**inputs):
    return case_of({"TYPE": "RADFRAC", "IN": "F", "OUT": {"D": "D", "B": "B"}, "NSTAGE": 14,
                    "FEED-STAGE": 7, "PRES1": 1.05, "DP-STAGE": 0.006, **inputs})


# -- the case file, without IDAES ------------------------------------------------------
@pytest.mark.parametrize("change, message", [
    (lambda c: c["STREAMS"]["F"]["MOLE-FRAC"].update(benzene=0.6), "adds up to"),
    (lambda c: c["BLOCKS"]["B1"].update({"MOLE-B": 3}), "give exactly 2"),
    (lambda c: c["BLOCKS"]["B1"].pop("MOLE-D"), "give exactly 2"),
    (lambda c: c["BLOCKS"]["B1"].update({"FEED-STAGE": 13}), "FEED-STAGE <= NSTAGE-2"),
    (lambda c: c["BLOCKS"]["B1"].update({"REFLUX": 2}), "no input REFLUX"),
    (lambda c: c["BLOCKS"]["B1"].update({"MOLE-RR": "2"}), "must be a number"),
    (lambda c: c["BLOCKS"]["B1"].update({"IN": "X"}), "no block makes it"),
    (lambda c: c["STREAMS"]["F"].pop("PRES"), "PRES must be given"),
    (lambda c: c["BLOCKS"]["B1"].update({"TYPE": "DSTWU"}), "TYPE must be one of"),
])
def test_mistakes_in_a_case_are_named(change, message):
    case = column(**{"MOLE-RR": 2, "MOLE-D": 50})
    Case.check(copy.deepcopy(case))
    change(case)
    with pytest.raises(Case.CaseError, match=message):
        Case.check(case)


def test_check_twice_gives_the_same():
    for name in [n for n in os.listdir(EXAMPLES) if n.endswith(".json")]:
        with open(os.path.join(EXAMPLES, name)) as f:
            case = json.load(f)
        if "COMPONENTS" in case:
            once = Case.read(case)
            assert Case.read(once) == once


def test_change_replaces_only_given_inputs():
    case = Case.read(column(**{"MOLE-FRAC-D": {"benzene": 0.9}, "MOLE-RR": 2}))
    new = Case.change(case, {"B1.MOLE-FRAC-D.benzene": 0.95, "B1.NSTAGE": 16.0, "F.TEMP": 80})
    assert new["BLOCKS"]["B1"]["MOLE-FRAC-D"] == {"benzene": 0.95}
    assert new["BLOCKS"]["B1"]["NSTAGE"] == 16 and isinstance(new["BLOCKS"]["B1"]["NSTAGE"], int)
    assert new["STREAMS"]["F"]["TEMP"] == 80 and case["STREAMS"]["F"]["TEMP"] == 95
    with pytest.raises(Case.CaseError):
        Case.change(case, {"B1.MOLE-D": 50})


# -- Aspen Plus as text and with a stand-in --------------------------------------------
def fake_results(case):
    case = Case.read(case)
    b = case["BLOCKS"]["B1"]
    stream = {"TEMP": 90.0, "PRES": 1.1, "MOLE-FLOW": 50.0,
              "MOLE-FRAC": {"benzene": 0.5, "toluene": 0.5}}
    return {"status": 0, "message": "optimal",
            "STREAMS": {"F": {**stream, "MOLE-FLOW": 100.0}, "D": dict(stream), "B": dict(stream)},
            "BLOCKS": {"B1": {"TYPE": "RADFRAC", "MOLE-RR": 2.0, "MOLE-D": 50.0, "Q1": -1500.0,
                              "QN": 1600.0,
                              "PROFILE": [{"STAGE": i + 1, "TEMP": 80.0 + i}
                                          for i in range(b["NSTAGE"])]}}}


def words(text):
    return " ".join(text.replace("&\n", " ").split())


def test_input_file_of_a_column():
    case = column(**{"MOLE-FRAC-D": {"benzene": 0.97}, "RECOV-D": {"benzene": 0.98}})
    text, _ = Aspen_case.text(case, fake_results(case))
    assert max(map(len, text.splitlines())) <= 80
    text = words(text)
    for part in ("BENZENE C6H6 / TOLUENE C7H8", "BLOCK B1 IN=F OUT=D B", "PARAM NSTAGE=14",
                 "FEEDS F 7 ON-STAGE", "PRODUCTS D 1 L / B 14 L", "P-SPEC 1 1.05",
                 "MOLE-RR=2 MOLE-D=50 DP-COND=0.006 DP-STAGE=0.006",
                 "SPEC 1 MOLE-FRAC 0.97 COMPS=BENZENE STREAMS=D",
                 "SPEC 2 MOLE-RECOV 0.98 COMPS=BENZENE STREAMS=D BASE-STREAMS=F",
                 "VARY 1 MOLE-RR", "VARY 2 MOLE-D", "T-EST 1 80.00 / 2 81.00"):
        assert part in text
    with pytest.raises(Case.CaseError, match="start values"):
        Aspen_case.text(case)
    fixed, notes = Aspen_case.text(case, fake_results(case), attempt=3)
    assert "    SPEC 1" not in fixed and "VARY" not in fixed and notes


@pytest.mark.parametrize("given, varied", [
    ({"MOLE-RR": 2, "MOLE-FRAC-D": {"benzene": 0.9}}, "MOLE-D"),
    ({"MOLE-D": 50, "MOLE-FRAC-D": {"benzene": 0.9}}, "MOLE-RR"),
    ({"MOLE-B": 50, "MOLE-FRAC-D": {"benzene": 0.9}}, "MOLE-RR"),
    ({"QN": 1500, "MOLE-FRAC-D": {"benzene": 0.9}}, "MOLE-RR"),
])
def test_one_purity_varies_what_is_not_given(given, varied):
    text = words(Aspen_case.text(column(**given), fake_results(column(**given)))[0])
    assert f"VARY 1 {varied} " in text and "VARY 2" not in text
    specs = text.split("COL-SPECS ")[1].split(" DP-COND")[0].split()
    assert len(specs) == 2


def test_unknown_alias_and_same_names_are_refused():
    case = case_of({"TYPE": "HEATER", "IN": "F", "OUT": "P", "TEMP": 60}, ["benzene", "furfural"])
    with pytest.raises(Case.CaseError, match="ASPEN-ID"):
        Aspen_case.text(case)
    case["ASPEN-ID"] = {"furfural": "C5H4O2"}
    assert "FURFURAL C5H4O2" in Aspen_case.text(case)[0]
    case["BLOCKS"]["B1"]["OUT"] = "f"
    with pytest.raises(Case.CaseError, match="upper"):
        Aspen_case.text(case)


class StandIn:
    """Answers like Aspen Plus after a run. Fails until attempt number `good`."""
    opened = []

    def __init__(self, filename, results, good):
        type(self).opened.append(filename)
        self.good = len(type(self).opened) >= good
        self.results, self.closed, self.saved = results, False, None
        self.Engine = types.SimpleNamespace(Run2=lambda: None)
        self.Application = types.SimpleNamespace(Tree=types.SimpleNamespace(FindNode=self.find))

    def SaveAs(self, name):
        self.saved = name

    def Close(self):
        self.closed = True

    def find(self, path):
        parts = path.strip("\\").split("\\")
        value = None
        if parts[-1] == "BLKSTAT":
            value = 0 if self.good else 1
        elif parts[1] == "Streams":
            s = self.results["STREAMS"][parts[2]]
            value = {"TEMP_OUT": s["TEMP"], "PRES_OUT": s["PRES"] - 1.01325,
                     "MOLEFLMX": s["MOLE-FLOW"],
                     "MOLEFRAC": s["MOLE-FRAC"].get(parts[-1].lower())}[parts[4]]
        elif parts[-1] in ("COND_DUTY", "REB_DUTY"):
            value = self.results["BLOCKS"][parts[2]][{"COND_DUTY": "Q1", "REB_DUTY": "QN"}[parts[-1]]]
        if value is None:
            return None
        return types.SimpleNamespace(value=value, ValueForUnit=lambda *unit: value)


@pytest.mark.parametrize("good, off", [(1, 0.0), (3, 0.0), (1, 10.0), (9, 0.0)])
def test_verify_goes_on_until_aspen_converges(tmp_path, good, off):
    case = column(**{"MOLE-FRAC-D": {"benzene": 0.5}, "MOLE-FRAC-B": {"toluene": 0.5}})
    start = fake_results(case)
    there = copy.deepcopy(start)
    there["STREAMS"]["D"]["TEMP"] += off
    StandIn.opened, made = [], []

    def opener(name, version):
        assert os.path.isfile(name)
        made.append(StandIn(name, there, good))
        return made[-1]

    out = Aspen_case.verify(case, str(tmp_path / "run"), start=start, opener=opener)
    assert all(a.closed for a in made)
    if good > 4:
        assert not out["converged"] and len(out["attempts"]) == 4
        return
    assert out["converged"] and len(out["attempts"]) == good and made[-1].saved
    assert out["agrees"] == (off == 0)
    if off:
        assert out["comparison"][0]["name"] == "D.TEMP"
        assert out["comparison"][0]["difference"] == pytest.approx(off)


# -- textbook equations ------------------------------------------------------------------
pytest.importorskip("idaes")
chemicals = pytest.importorskip("chemicals")


@pytest.fixture(scope="module")
def solve():
    """Results of a case, each solved once."""
    done = {}

    def get(case):
        key = json.dumps(case, sort_keys=True)
        if key not in done:
            model = Design.link(case)
            assert model.status == 0, model.message
            out = Design.summary(model)
            assert out["balance"]["element_error"] < 1e-5
            done[key] = out
        return done[key]
    return get


class Pure:
    """Properties from the correlations of the chemicals package, integrated numerically."""
    def __init__(self, name):
        from chemicals import (CAS_from_any, Hfg, Tc, heat_capacity, phase_change, vapor_pressure)
        cas = CAS_from_any(name)
        self.Tc, self.Hf = Tc(cas), Hfg(cas)
        row = vapor_pressure.Psat_data_Perrys2_8.loc[cas]
        self.psat = [float(row[f"C{i}"]) for i in range(1, 6)]
        row = phase_change.phase_change_data_Perrys2_150.loc[cas]
        self.hv = [float(row[f"C{i}"]) for i in range(1, 5)]
        row = heat_capacity.Cp_data_Poling.loc[cas]
        self.cp = [float(row[f"a{i}"]) for i in range(5)]

    def P(self, T):
        a, b, c, d, e = self.psat
        return math.exp(a + b / T + c * math.log(T) + d * T**e)

    def gas(self, T):
        from scipy.integrate import quad
        return self.Hf + quad(lambda t: R * sum(a * t**i for i, a in enumerate(self.cp)),
                              298.15, T)[0]

    def liquid(self, T):
        a, b, c, d = self.hv
        r = T / self.Tc
        return self.gas(T) - a * (1 - r) ** (b + c * r + d * r * r)


@pytest.fixture(scope="module")
def pure():
    return {c: Pure(c) for c in ("benzene", "toluene", "water", "methanol", "hydrogen", "methane")}


def enthalpy(pure, x, T, vapour):
    return sum(f * (pure[c].gas(T) if vapour else pure[c].liquid(T)) for c, f in x.items() if f)


def flash(pure, z, T, P):
    """Rachford-Rice: vapour fraction, x, y."""
    from scipy.optimize import brentq
    K = {c: pure[c].P(T) / P for c in z}
    V = brentq(lambda v: sum(z[c] * (K[c] - 1) / (1 + v * (K[c] - 1)) for c in z), 0, 1)
    x = {c: z[c] / (1 + V * (K[c] - 1)) for c in z}
    return V, x, {c: K[c] * x[c] for c in z}


@pytest.mark.parametrize("name, Tb, hvap, hf", [   # CRC Handbook: degC, kJ/mol, kJ/mol
    ("benzene", 80.1, 30.72, 82.9), ("toluene", 110.6, 33.18, 50.4), ("water", 100.0, 40.65, -241.8),
    ("methanol", 64.6, 35.21, -201.0), ("n-hexane", 68.7, 28.85, -166.9),
    ("p-xylene", 138.3, 35.67, 17.9), ("acetone", 56.1, 29.10, -217.1)])
def test_component_data_against_handbook(name, Tb, hvap, hf):
    from Pynotes.Column_start import StageColumn
    from Pynotes.Idaes_properties import component_data
    import numpy as np
    data = component_data(name)
    column = StageColumn([data], 1, [1], 0, [101325] * 5, 3)
    T = np.array([Tb + 273.15])
    assert column.pressure(T)[0][0, 0] == pytest.approx(101325, rel=0.02)
    gas, liquid = column.enthalpies(T)
    assert (gas - liquid)[0, 0] / 1000 == pytest.approx(hvap, rel=0.02)
    assert data["hf_gas"] / 1000 == pytest.approx(hf, abs=1.5)


@pytest.mark.parametrize("seed", range(3))
def test_flash(solve, pure, seed):
    rng = random.Random(seed)
    z = rng.uniform(0.3, 0.7)
    P = rng.uniform(0.8, 4)
    feed = {"TEMP": 25, "PRES": 5, "MOLE-FLOW": rng.uniform(20, 300),
            "MOLE-FRAC": {"benzene": z, "toluene": 1 - z}}
    want = rng.uniform(0.2, 0.8)
    out = solve(case_of({"TYPE": "FLASH2", "IN": "F", "OUT": {"V": "V", "L": "L"}, "VFRAC": want,
                         "PRES": P}, feed=feed))
    V, L = out["STREAMS"]["V"], out["STREAMS"]["L"]
    T = V["TEMP"] + 273.15
    fraction, x, y = flash(pure, feed["MOLE-FRAC"], T, P * 1e5)
    assert fraction == pytest.approx(want, abs=2e-3)
    assert V["MOLE-FLOW"] / feed["MOLE-FLOW"] == pytest.approx(want, abs=1e-5)
    assert V["MOLE-FRAC"]["benzene"] == pytest.approx(y["benzene"], abs=1e-3)
    assert L["MOLE-FRAC"]["benzene"] == pytest.approx(x["benzene"], abs=1e-3)
    duty = (V["MOLE-FLOW"] * enthalpy(pure, y, T, True) + L["MOLE-FLOW"] * enthalpy(pure, x, T, False)
            - feed["MOLE-FLOW"] * enthalpy(pure, feed["MOLE-FRAC"], 298.15, False)) / 3600
    assert out["BLOCKS"]["B1"]["DUTY"] == pytest.approx(duty, rel=3e-3)


def peng_robinson(x, T, P, vapour):
    """Fugacity coefficients of a mixture without interaction parameters."""
    from chemicals import CAS_from_any, Pc, Tc, omega
    import numpy as np
    a, b = [], []
    for c in x:
        cas = CAS_from_any(c)
        t, p, w = Tc(cas), Pc(cas), omega(cas)
        m = 0.37464 + 1.54226 * w - 0.26992 * w * w
        a.append(0.45724 * (R * t) ** 2 / p * (1 + m * (1 - math.sqrt(T / t))) ** 2)
        b.append(0.07780 * R * t / p)
    f = list(x.values())
    root = sum(xi * math.sqrt(ai) for xi, ai in zip(f, a))
    A, B = root**2 * P / (R * T) ** 2, sum(xi * bi for xi, bi in zip(f, b)) * P / (R * T)
    roots = np.roots([1, B - 1, A - 3 * B * B - 2 * B, -(A * B - B * B - B**3)])
    real = [r.real for r in roots if abs(r.imag) < 1e-9 and r.real > B]
    Z = max(real) if vapour else min(real)
    s = math.sqrt(2)
    return {c: math.exp(bi / (B * R * T / P) * (Z - 1) - math.log(Z - B) - A / (2 * s * B) * (
        2 * math.sqrt(ai) / root - bi / (B * R * T / P))
        * math.log((Z + (1 + s) * B) / (Z + (1 - s) * B))) for c, ai, bi in zip(x, a, b)}


def test_peng_robinson_flash_has_equal_fugacities(solve):
    out = solve(case_of({"TYPE": "FLASH2", "IN": "F", "OUT": {"V": "V", "L": "L"}, "VFRAC": 0.4,
                         "PRES": 8}, method="PENG-ROB",
                        feed={"TEMP": 60, "PRES": 9, "MOLE-FLOW": 100,
                              "MOLE-FRAC": {"benzene": 0.45, "toluene": 0.55}}))
    V, L = out["STREAMS"]["V"], out["STREAMS"]["L"]
    T = V["TEMP"] + 273.15
    top = peng_robinson(V["MOLE-FRAC"], T, 8e5, True)
    low = peng_robinson(L["MOLE-FRAC"], T, 8e5, False)
    for c in BT:
        assert V["MOLE-FRAC"][c] * top[c] == pytest.approx(L["MOLE-FRAC"][c] * low[c], rel=5e-3)


def check_column(case, out, pure, total=True):
    """Every stage of the profile against the equilibrium and balance equations."""
    b, r = case["BLOCKS"]["B1"], out["BLOCKS"]["B1"]
    F, z = case["STREAMS"]["F"]["MOLE-FLOW"], case["STREAMS"]["F"]["MOLE-FRAC"]
    profile, n = r["PROFILE"], b["NSTAGE"]
    D, B = out["STREAMS"]["D"], out["STREAMS"]["B"]
    assert D["MOLE-FLOW"] + B["MOLE-FLOW"] == pytest.approx(F, rel=1e-6)
    h_feed = enthalpy(pure, z, case["STREAMS"]["F"]["TEMP"] + 273.15, False)
    h_D = enthalpy(pure, D["MOLE-FRAC"], D["TEMP"] + 273.15, not total)
    h_B = enthalpy(pure, B["MOLE-FRAC"], B["TEMP"] + 273.15, False)
    size = r["QN"] * 3600
    assert (F * h_feed + (r["QN"] + r["Q1"]) * 3600 - D["MOLE-FLOW"] * h_D
            - B["MOLE-FLOW"] * h_B) == pytest.approx(0, abs=3e-3 * size)
    for i, stage in enumerate(profile):
        P = (b["PRES1"] + i * b["DP-STAGE"]) * 1e5
        assert stage["PRES"] * 1e5 == pytest.approx(P, rel=1e-6)
        if i == 0 and total:
            assert sum(x * pure[c].P(stage["TEMP"] + 273.15) for c, x in D["MOLE-FRAC"].items()
                       ) == pytest.approx(P, rel=1e-3)   # bubble point
            continue
        for c in z:
            assert stage["Y"][c] == pytest.approx(
                stage["X"][c] * pure[c].P(stage["TEMP"] + 273.15) / P, rel=5e-3, abs=1e-6)
    # Envelope from the top to below stage i: the vapour that rises is liquid + distillate
    for i in range(1, n - 1):
        up, down = profile[i + 1], profile[i]
        feed = F if i + 1 >= b["FEED-STAGE"] else 0
        assert up["V"] + feed == pytest.approx(down["L"] + D["MOLE-FLOW"], rel=1e-4)
        for c in z:
            assert up["V"] * up["Y"][c] + feed * z[c] == pytest.approx(
                down["L"] * down["X"][c] + D["MOLE-FLOW"] * D["MOLE-FRAC"][c], abs=2e-4 * F)
        heat = (up["V"] * enthalpy(pure, up["Y"], up["TEMP"] + 273.15, True) + feed * h_feed
                + r["Q1"] * 3600 - D["MOLE-FLOW"] * h_D
                - down["L"] * enthalpy(pure, down["X"], down["TEMP"] + 273.15, False))
        assert heat == pytest.approx(0, abs=3e-3 * size)


@pytest.mark.parametrize("seed", range(3))
def test_column_with_random_inputs(solve, pure, seed):
    rng = random.Random(100 + seed)
    n = rng.randint(10, 20)
    case = column(**{"NSTAGE": n, "FEED-STAGE": rng.randint(4, n - 4),
                     "MOLE-RR": rng.uniform(1, 4), "MOLE-D": rng.uniform(30, 70),
                     "PRES1": rng.uniform(0.9, 2)})
    z = rng.uniform(0.3, 0.7)
    case["STREAMS"]["F"].update({"TEMP": 60, "PRES": 3, "MOLE-FRAC": {"benzene": z, "toluene": 1 - z}})
    out = solve(case)
    b, r = case["BLOCKS"]["B1"], out["BLOCKS"]["B1"]
    assert out["STREAMS"]["D"]["MOLE-FLOW"] == pytest.approx(b["MOLE-D"], rel=1e-6)
    assert r["PROFILE"][1]["V"] == pytest.approx((b["MOLE-RR"] + 1) * b["MOLE-D"], rel=1e-4)
    check_column(case, out, pure)


def test_column_with_high_purity(solve, pure):
    case = column(**{"NSTAGE": 45, "FEED-STAGE": 22, "DP-STAGE": 0.0,
                     "MOLE-FRAC-D": {"benzene": 0.9995}, "MOLE-FRAC-B": {"toluene": 0.9995}})
    case["STREAMS"]["F"]["TEMP"] = 70
    out = solve(case)
    assert out["STREAMS"]["D"]["MOLE-FRAC"]["benzene"] == pytest.approx(0.9995, abs=1e-6)
    assert out["STREAMS"]["B"]["MOLE-FRAC"]["toluene"] == pytest.approx(0.9995, abs=1e-6)
    check_column(case, out, pure)


def test_column_with_partial_condenser(solve, pure):
    case = case_of({"TYPE": "RADFRAC", "IN": "F", "OUT": {"D": "D", "B": "B"}, "NSTAGE": 16,
                    "FEED-STAGE": 11, "PRES1": 1.1, "DP-STAGE": 0.005, "CONDENSER": "PARTIAL-V",
                    "MOLE-FRAC-D": {"methanol": 0.97}, "RECOV-D": {"methanol": 0.98}},
                   ["methanol", "water"], {"TEMP": 50, "PRES": 2, "MOLE-FLOW": 200,
                                           "MOLE-FRAC": {"methanol": 0.4, "water": 0.6}})
    out = solve(case)
    D = out["STREAMS"]["D"]
    assert D["MOLE-FRAC"]["methanol"] * D["MOLE-FLOW"] == pytest.approx(0.98 * 80, rel=1e-5)
    check_column(case, out, pure, total=False)


def test_impossible_column_says_what_is_possible():
    from Pynotes.Idaes_case import BuildError
    with pytest.raises(BuildError, match="the closest is"):
        Design.link(column(**{"NSTAGE": 6, "FEED-STAGE": 3, "MOLE-FRAC-D": {"benzene": 0.999},
                              "MOLE-FRAC-B": {"toluene": 0.999}}))


@pytest.mark.parametrize("given", [{"AREA": 15}, {"T-HOT": 60}, {"DUTY": 200}])
def test_exchanger(solve, pure, given):
    case = {"COMPONENTS": ["benzene", "toluene", "water"], "STREAMS": {
        "H": {"TEMP": 100, "PRES": 4, "MOLE-FLOW": 100, "MOLE-FRAC": {"benzene": .5, "toluene": .5}},
        "W": {"TEMP": 25, "PRES": 4, "MOLE-FLOW": 400, "MOLE-FRAC": {"water": 1}}},
        "BLOCKS": {"E1": {"TYPE": "HEATX", "IN": {"HOT": "H", "COLD": "W"},
                          "OUT": {"HOT": "H2", "COLD": "W2"}, "U": 0.5, "FT": 0.9, **given}}}
    out = solve(case)
    s, r = out["STREAMS"], out["BLOCKS"]["E1"]
    a, b = s["H"]["TEMP"] - s["W2"]["TEMP"], s["H2"]["TEMP"] - s["W"]["TEMP"]
    assert r["DUTY"] == pytest.approx(0.5 * 0.9 * r["AREA"] * (a - b) / math.log(a / b), rel=1e-4)
    for name, sign in (("H", 1), ("W", -1)):
        x = case["STREAMS"][name]["MOLE-FRAC"]
        change = sum(k * enthalpy(pure, x, s[n]["TEMP"] + 273.15, False)
                     for k, n in ((1, name), (-1, name + "2")))
        assert r["DUTY"] == pytest.approx(sign * change * s[name]["MOLE-FLOW"] / 3600, rel=3e-3)
    (key, number), = given.items()
    assert r[key] == pytest.approx(number, rel=1e-5)


HDA = {"R1": {"STOIC": {"toluene": -1, "hydrogen": -1, "benzene": 1, "methane": 1},
              "PRE-EXP": 6.3e10, "ACT-ENERGY": 217.6, "EXP": {"toluene": 1, "hydrogen": 0.5}}}
GASES = ["hydrogen", "methane", "benzene", "toluene"]
HOT = {"TEMP": 640, "PRES": 34, "MOLE-FLOW": 500,
       "MOLE-FRAC": {"hydrogen": 0.6, "methane": 0.2, "toluene": 0.2}}


def rate(flows, T, P):
    """kmol/m3/s for flows in any unit; concentrations of an ideal gas in kmol/m3."""
    total = sum(flows.values())
    C = {c: n / total * P / (R * T) / 1000 for c, n in flows.items()}
    return 6.3e10 * math.exp(-217600 / R / T) * max(C["toluene"], 0) * max(C["hydrogen"], 0) ** 0.5


def reactor(**block):
    return case_of({"IN": "F", "OUT": "P", "PHASE": "V", **block}, GASES, HOT, REACTIONS=HDA)


def made(out):
    P = out["STREAMS"]["P"]
    return {c: x * P["MOLE-FLOW"] for c, x in P["MOLE-FRAC"].items()}, P["TEMP"] + 273.15


def test_stirred_tank(solve):
    flows, T = made(solve(reactor(TYPE="RCSTR", TEMP=660, VOL=12, REACTIONS=["R1"])))
    assert T == pytest.approx(933.15)
    assert flows["benzene"] == pytest.approx(rate(flows, T, 34e5) * 12 * 3600, rel=1e-4)


@pytest.mark.parametrize("heat", [{"TEMP": 640}, {"ADIABATIC": True}])
def test_plug_flow(solve, pure, heat):
    from scipy.integrate import solve_ivp
    from scipy.optimize import brentq
    flows, T = made(solve(reactor(TYPE="RPLUG", LENGTH=5, DIAM=1.4, REACTIONS=["R1"], **heat)))
    start = {c: 500 * HOT["MOLE-FRAC"].get(c, 0) for c in GASES}

    def at(extent):
        return {c: n + extent * HDA["R1"]["STOIC"][c] for c, n in start.items()}

    def total(n, temperature):
        return sum(f * pure[c].gas(temperature) for c, f in n.items())

    def temperature(extent):
        if "TEMP" in heat:
            return 913.15
        return brentq(lambda t: total(at(extent), t) - total(start, 913.15), 800, 1300)

    path = solve_ivp(lambda V, e: [rate(at(e[0]), temperature(e[0]), 34e5) * 3600],
                     (0, math.pi / 4 * 1.4**2 * 5), [0], rtol=1e-8, atol=1e-8)
    extent = path.y[0, -1]
    assert 5 < extent < 95    # a real test: neither nothing nor everything reacts
    assert flows["benzene"] == pytest.approx(extent, rel=2e-3)
    assert T == pytest.approx(temperature(extent), abs=0.3)


def test_adiabatic_conversion(solve, pure):
    out = solve(reactor(TYPE="RSTOIC", DUTY=0, REACTIONS={"R1": {"CONV": 0.7, "KEY": "toluene"}}))
    flows, T = made(out)
    assert flows["toluene"] == pytest.approx(30, rel=1e-6)
    into = sum(500 * x * pure[c].gas(913.15) for c, x in HOT["MOLE-FRAC"].items())
    assert sum(n * pure[c].gas(T) for c, n in flows.items()) == pytest.approx(into, abs=5e3)


def test_recycle_closes(solve):
    out = solve(os.path.join(EXAMPLES, "flash_recycle.json"))
    s = out["STREAMS"]
    assert s["R"]["MOLE-FLOW"] == pytest.approx(0.6 * s["L"]["MOLE-FLOW"], rel=1e-6)
    for c in BT:
        assert s["FEED"]["MOLE-FLOW"] * 0.5 == pytest.approx(
            sum(s[n]["MOLE-FLOW"] * s[n]["MOLE-FRAC"][c] for n in ("V", "PURGE")), rel=1e-6)
    work = s["R"]["MOLE-FLOW"] / 3.6 / 9000 * 0.3e5 / 0.75 / 1000   # about 9000 mol/m3
    assert out["BLOCKS"]["P1"]["WNET"] == pytest.approx(work, rel=0.15)


# -- design commands -----------------------------------------------------------------------
def test_scan_cost_and_names(solve):
    case = column(**{"MOLE-FRAC-D": {"benzene": 0.95}, "MOLE-FRAC-B": {"toluene": 0.95}})
    out = Design.scan(case, {"B1.NSTAGE": [14, 18, 6]}, ["TAC", "B1.MOLE-RR", "D.MOLE-FRAC.benzene"])
    first, second, third = out["rows"]
    assert third["status"] == 1 and out["failed"] == 1     # FEED-STAGE 7 of 6
    assert second["B1.MOLE-RR"] < first["B1.MOLE-RR"]
    assert first["D.MOLE-FRAC.benzene"] == pytest.approx(0.95, abs=1e-6)
    assert out["lowest_TAC"]["TAC"] == min(first["TAC"], second["TAC"]) > 0


def test_optimize_finds_the_known_point(tmp_path, pure):
    """The hottest flash with at most half vapour has exactly half vapour."""
    from scipy.optimize import brentq
    z = {"benzene": 0.5, "toluene": 0.5}
    def excess(T):   # Rachford-Rice at a vapour fraction of 0.5
        K = [pure[c].P(T) / 1.2e5 for c in z]
        return sum(0.5 * (k - 1) / (1 + 0.5 * (k - 1)) for k in K)

    best = brentq(excess, 340, 420) - 273.15
    config = {
        "case": case_of({"TYPE": "FLASH2", "IN": "F", "OUT": {"V": "V", "L": "L"}, "TEMP": 98,
                         "PRES": 1.2}),
        "variables": [{"input": "B1.TEMP", "lb": 95, "ub": 105, "decimal": 3}],
        "objective": {"result": "V.TEMP", "sense": "max"},
        "constraints": [{"result": "B1.VFRAC", "ub": 0.5}],
        "method": "pso", "iterations": 12, "population": 8}
    out = Design.optimize(config, str(tmp_path / "opt"))
    assert out["best"]["variables"]["B1.TEMP"] == pytest.approx(best, abs=0.1)
    again = Design.summary(Design.link(out["best_case"]))
    assert again["BLOCKS"]["B1"]["VFRAC"] <= 0.5 + 1e-6
    config["method"] = "ipopt"
    with pytest.raises(Case.CaseError, match="ipopt"):
        Design.optimize(config, str(tmp_path / "opt2"))


def test_command_line(capsys, tmp_path):
    file = os.path.join(EXAMPLES, "column.json")
    assert Design.main(["check", file, "--set", "T1.NSTAGE=24", "--save",
                        str(tmp_path / "new.json")]) == 0
    assert json.loads(capsys.readouterr().out)["order"] == ["T1"]
    assert Case.read(str(tmp_path / "new.json"))["BLOCKS"]["T1"]["NSTAGE"] == 24
    assert Design.main(["check", file, "--set", "T1.NSTAGES=24"]) == 2
    assert "not an input" in json.loads(capsys.readouterr().out)["error"]
    assert Design.main(["blocks", "RADFRAC"]) == 0
    assert "MOLE-RR" in json.loads(capsys.readouterr().out)["RADFRAC"]["exactly"][0]["of"]
    assert Design.main(["cost", os.path.join(EXAMPLES, "hda.json")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["uncosted"] and report["units"]["fs.RX"]["capital"] > 0

"""Tests of the IDAES link. Needs idaes-pse and IPOPT: pytest tests

Expected values are worked out here from the published formulas or by scanning the
model, not copied from earlier output of the code under test.
"""
import json
import math
import os
import random
import subprocess
import sys

import pytest

pytest.importorskip("idaes")
from pyomo.environ import ConcreteModel, value

from idaes.core import FlowsheetBlock
from idaes.models.properties.activity_coeff_models.BTX_activity_coeff_VLE import (
    BTXParameterBlock,
)
from idaes.models.unit_models import CSTR, Heater, HeatExchanger, PressureChanger
from idaes.models.unit_models.pressure_changer import ThermodynamicAssumption

from Pynotes import Economics as eco
from Pynotes import Idaes_economics as ieco
from Pynotes import Units as units
from Pynotes.Idaes_commander import IdaesLinkError, link2idaes, parse_units, to_units
from Pynotes.Idaes_optimize import optimize_idaes
from Pynotes.Report import tea

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(ROOT, "Examples", "IDAES-oriented optimization")
FLASH = os.path.join(EXAMPLES, "flash_model.py")
T_OUT = "fs.H101.outlet.temperature[0]"
CEPCI = 821.1


def turton_hx(area, barg):
    """Bare module cost of a carbon steel exchanger, kUSD. Turton et al., Appendix A."""
    k = (4.3247, -0.3030, 0.1634) if area > 10 else (3.3444, 0.2745, -0.0472)
    x = math.log10(area)
    purchase = 10 ** (k[0] + k[1] * x + k[2] * x * x)
    p = math.log10(barg) if barg >= 5 else None
    fp = 1 if p is None else 10 ** (0.03881 - 0.11272 * p + 0.08183 * p * p)
    return purchase * (1.63 + 1.66 * fp) / 1000 * CEPCI / 397


@pytest.fixture(scope="module")
def flash():
    model = link2idaes(FLASH)
    assert model.status == 0, model.message
    return model


@pytest.fixture(autouse=True)
def _start_point(request):
    if "flash" in request.fixturenames:
        request.getfixturevalue("flash").reset()


# -- link -----------------------------------------------------------------------
def test_set_run_get_with_units(flash):
    flash.set(T_OUT, 94, "degC")
    assert flash.run() == 0
    assert flash.get(T_OUT) == pytest.approx(367.15)
    assert flash.get(T_OUT, "degC") == pytest.approx(94)
    assert flash.get("fs.H101.heat_duty[0]", "kW") == pytest.approx(
        flash.get("fs.H101.heat_duty[0]") / 1000)
    assert flash.get("fs.H101.inlet.flow_mol[0]", "kmol/hr") == pytest.approx(40 * 3.6)


def test_the_units_of_aspen_also_work_here(flash):
    path = "fs.F101.inlet.pressure[0]"
    pressure = "fs.H101.inlet.pressure[0]"
    flash.set(pressure, 0.5, units.PRESSURE_BARG)
    assert flash.get(pressure) == pytest.approx(1.51325e5)
    assert flash.get(pressure, "barg") == flash.get(pressure, units.PRESSURE_BARG)
    flash.set(T_OUT, 97, units.TEMPERATURE_C)
    assert flash.run() == 0
    assert flash.get(T_OUT, "K") == pytest.approx(370.15)
    assert flash.get(path, units.PRESSURE_BARG) == pytest.approx(0.5)


def test_every_unit_of_Units_py():
    """Each constant against the same quantity in other units."""
    from pyomo.environ import units as u

    for unit, quantity, expected in (
        (units.AREA_M2, 100 * u.ft**2, 9.290304), (units.LENGTH_M, 10 * u.ft, 3.048),
        (units.VOLUME_M3, 1000 * u.L, 1.0), (units.VOLUME_FLOW_M3_S, 3600 * u.m**3 / u.hr, 1.0),
        (units.POWER_KW, 3.6 * u.GJ / u.hr, 1000.0), (units.TEMPERATURE_C, 300 * u.K, 26.85),
        (units.PRESSURE_BARG, 2 * u.atm, 1.01325),
    ):
        assert to_units(quantity, unit) == pytest.approx(expected), unit.name
    assert {v.name for v in vars(units).values() if isinstance(v, units.Unit)} == {
        "m^2", "m", "m^3", "m^3/s", "kW", "degC", "barg"}


def test_material_balance(flash):
    flash.run()
    out = sum(
        flash.get(f"fs.F101.{p}.flow_mol[0]")
        * flash.get(f"fs.F101.{p}.mole_frac_comp[0,benzene]")
        for p in ("vap_outlet", "liq_outlet"))
    assert out == pytest.approx(20, rel=1e-6)


def test_result_does_not_depend_on_order(flash):
    def duty(temperature):
        flash.reset()
        flash.set(T_OUT, temperature)
        assert flash.run() == 0
        return flash.get("fs.H101.heat_duty[0]")

    first = duty(367)
    duty(371)
    assert duty(367) == pytest.approx(first, rel=1e-9)


@pytest.mark.parametrize("path, text", [
    ("fs.nothing", "Nothing"),
    ("fs.H101.heat_duty[0]", "not fixed"),
    ("fs.H101.inlet.color", "has no"),
    ("fs.H101.inlet.mole_frac_comp", "needs an index"),
])
def test_wrong_inputs_are_explained(flash, path, text):
    with pytest.raises(IdaesLinkError, match=text):
        flash.set(path, 1)


def test_unknown_unit():
    with pytest.raises(IdaesLinkError, match="Unknown unit"):
        parse_units("furlongz/s")


def test_degrees_of_freedom_are_checked():
    def loose():
        m = ConcreteModel()
        m.fs = FlowsheetBlock(dynamic=False)
        m.fs.p = BTXParameterBlock(valid_phase=("Liq", "Vap"), activity_coeff_model="Ideal")
        m.fs.H = Heater(property_package=m.fs.p)
        return m

    with pytest.raises(IdaesLinkError, match="degrees of freedom"):
        link2idaes(loose)


def test_failed_run_reports_1_and_keeps_start(flash):
    flash.set("fs.H101.inlet.mole_frac_comp[0,benzene]", 0.9)  # sum is now 1.4
    assert flash.run() == 1
    flash.reset()
    assert flash.run() == 0


def test_recycle_converges_over_the_whole_range():
    """From the start point IPOPT cannot reach some of these in one jump."""
    model = link2idaes(os.path.join(EXAMPLES, "recycle_model.py"))
    for temperature in (364, 365.4, 369.5, 371):
        for split in (0.05, 0.4, 0.8, 0.9):
            model.reset()
            model.set("fs.H101.outlet.temperature[0]", temperature)
            model.set("fs.S101.split_fraction[0,recycle]", split)
            assert model.run() == 0, (temperature, split, model.message)
            assert model.get("fs.H101.outlet.temperature[0]") == temperature
            benzene = sum(
                model.get(f"{port}.flow_mol[0]") * model.get(f"{port}.mole_frac_comp[0,benzene]")
                for port in ("fs.C101.outlet", "fs.S101.purge"))
            assert benzene == pytest.approx(24, rel=1e-5)


# -- economics --------------------------------------------------------------------
def test_heating_agrees_with_economics():
    """Heating works in Economics.exchanger, so both must agree there."""
    rng = random.Random()
    for _ in range(200):
        Ti, To = sorted(rng.uniform(20, 240) for _ in range(2))
        if To - Ti < 1 or min(abs(To - s) for s in (110, 150, 174)) < 1e-6:
            continue
        steam = 254 if To > 174 else 184 if To > 150 else 160 if To > 110 else 120
        Q = 0.568 * rng.uniform(2, 900) * (To - Ti) / math.log((steam - Ti) / (steam - To))
        P = rng.uniform(0, 30)
        expected = eco.exchanger(Ti, To, Q, P, CEPCI)
        got = ieco._utility_exchanger(Ti, To, Q, P, CEPCI, [])
        assert got[0] == pytest.approx(expected[0], abs=0.02)
        assert got[1] == pytest.approx(expected[1], abs=0.02)


def test_cooling_by_hand():
    # 100 -> 60 degC with cooling water 30 -> 40 degC, 500 kW
    lmtd = ((100 - 40) - (60 - 30)) / math.log((100 - 40) / (60 - 30))
    area = 500 / 0.852 / lmtd
    capital, operating, got_area = ieco._utility_exchanger(100, 60, -500, 0, CEPCI, [])
    assert got_area == pytest.approx(area)
    assert capital == pytest.approx(turton_hx(area, 0), abs=0.01)
    assert operating == pytest.approx(500 * 3600 * 8000 / 1e6 * 0.378 / 1000, abs=0.01)


def test_heater_cost_from_flowsheet(flash):
    flash.run()
    report = ieco.cost_report(flash)
    Q = flash.get("fs.H101.heat_duty[0]") / 1000
    Ti, To = 300 - 273.15, 368 - 273.15
    area = Q / 0.568 / ((To - Ti) / math.log((120 - Ti) / (120 - To)))
    assert report["units"]["fs.H101"]["capital"] == pytest.approx(turton_hx(area, 0), abs=0.01)
    assert report["TAC"] == pytest.approx(report["TOC"] + report["TCC"] / 3, abs=0.01)


def test_flash_duty_is_not_free(flash):
    base = ieco.cost_report(flash)["units"]["fs.F101"]
    flash.set("fs.F101.heat_duty[0]", 200, "kW")
    assert flash.run() == 0
    heated = ieco.cost_report(flash)["units"]["fs.F101"]
    assert base["operating"] == 0
    assert heated["operating"] > 0


def test_report_has_the_shape_of_the_aspen_one_and_goes_into_tea(flash):
    flash.run()
    report = ieco.cost_report(flash)
    assert set(report) == {"units", "uncosted", "errors", "TCC", "TOC", "TAC", "Nnp", "basis"}
    for unit in report["units"].values():
        assert set(unit) == {"type", "capital", "operating", "size", "notes", "Nnp"}
    # The heater needs an operator, the adiabatic flash vessel does not
    assert {n: u["Nnp"] for n, u in report["units"].items()} == {"fs.H101": 1, "fs.F101": 0}
    benzene = 20 * 0.07811 * 3600  # kg/h
    price = tea(report, {"benzene": (benzene, None)})["minimum_price"]
    assert tea(report, {"benzene": (benzene, price)})["IRR"] == pytest.approx(0.15, abs=1e-4)


def test_no_utility_is_an_error_not_a_price():
    for args in ((0, -60, -100), (20, 260, 100)):
        with pytest.raises(ieco.CostingError):
            ieco._utility_exchanger(*args, 0, CEPCI, [])


def _btx(unit, phase=("Liq", "Vap"), T=330.0, P=101325.0, **config):
    m = ConcreteModel()
    m.fs = FlowsheetBlock(dynamic=False)
    m.fs.p = BTXParameterBlock(valid_phase=phase, activity_coeff_model="Ideal")
    m.fs.U = unit(property_package=m.fs.p, **config)
    m.fs.U.inlet.flow_mol.fix(40)
    m.fs.U.inlet.temperature.fix(T)
    m.fs.U.inlet.pressure.fix(P)
    m.fs.U.inlet.mole_frac_comp[0, "benzene"].fix(0.5)
    m.fs.U.inlet.mole_frac_comp[0, "toluene"].fix(0.5)
    return m


def test_cooler_has_a_cost():
    def build():
        m = _btx(Heater, T=360)
        m.fs.U.outlet.temperature.fix(325)
        m.fs.U.initialize()
        return m

    report = ieco.cost_report(link2idaes(build))
    unit = report["units"]["fs.U"]
    assert unit["size"]["duty_kW"] < 0
    assert unit["capital"] > 0 and unit["operating"] > 0


def _saponification_feed(port, T):
    port.flow_vol.fix(1e-3)
    port.temperature.fix(T)
    port.pressure.fix(101325)
    for comp, number in {"H2O": 55388.0, "NaOH": 100.0, "EthylAcetate": 100.0,
                         "SodiumAcetate": 1e-8, "Ethanol": 1e-8}.items():
        port.conc_mol_comp[0, comp].fix(number)


def test_pump():
    from idaes.models.properties.examples.saponification_thermo import (
        SaponificationParameterBlock)

    def build():
        m = ConcreteModel()
        m.fs = FlowsheetBlock(dynamic=False)
        m.fs.p = SaponificationParameterBlock()
        m.fs.U = PressureChanger(property_package=m.fs.p,
                                 thermodynamic_assumption=ThermodynamicAssumption.pump)
        _saponification_feed(m.fs.U.inlet, 303.15)
        m.fs.U.deltaP.fix(1e5)
        m.fs.U.efficiency_pump.fix(0.75)
        m.fs.U.initialize()
        return m

    report = ieco.cost_report(link2idaes(build))
    # 1e-3 m3/s through 1 bar at 75 % efficiency, below the smallest pump of 1 kW
    kW = 1e-3 * 1e5 / 0.75 / 1000
    unit = report["units"]["fs.U"]
    assert unit["size"]["work_kW"] == pytest.approx(kW, rel=1e-4)
    assert unit["capital"] == pytest.approx(
        10 ** 3.3892 * (1.89 + 1.35 * 1.6) / 1000 * CEPCI / 397, abs=0.01)


def test_compressor_from_flowsheet():
    from idaes.models.properties import iapws95
    from idaes.models.unit_models import Compressor
    from pyomo.environ import units as pyunits

    def build():
        m = ConcreteModel()
        m.fs = FlowsheetBlock(dynamic=False)
        m.fs.p = iapws95.Iapws95ParameterBlock()
        m.fs.C = Compressor(property_package=m.fs.p)
        m.fs.C.inlet.flow_mol.fix(100)
        m.fs.C.inlet.pressure.fix(2e5)
        m.fs.C.inlet.enth_mol.fix(value(iapws95.htpx(450 * pyunits.K, 2e5 * pyunits.Pa)))
        m.fs.C.ratioP.fix(2)
        m.fs.C.efficiency_isentropic.fix(0.8)
        m.fs.C.initialize()
        return m

    model = link2idaes(build)
    unit = ieco.cost_report(model)["units"]["fs.C"]
    kW = 100 * (model.get("fs.C.outlet.enth_mol[0]") - model.get("fs.C.inlet.enth_mol[0]")) / 1000
    assert unit["size"]["work_kW"] == pytest.approx(kW, rel=1e-5)
    assert unit["operating"] == pytest.approx(kW * 3600 * 8000 / 1e6 * 16.9 / 1000, abs=0.02)


def test_compressor_power_is_in_kW():
    class Unit:
        work_mechanical = {0: None}

    for kW, machines in ((500, 1), (7000, 3)):
        original, ieco._kW = ieco._kW, lambda _: kW
        try:
            capital, operating, size = ieco._cost_compressor(Unit, 0, ieco.DEFAULTS, [])
        finally:
            ieco._kW = original
        x = math.log10(kW / machines)
        purchase = 10 ** (2.2897 + 1.3604 * x - 0.1027 * x * x)
        assert size["machines"] == machines
        assert capital == pytest.approx(
            machines * purchase * 2.7 / 1000 * CEPCI / 397, abs=0.05)
        # kW * s/year -> GJ/year, 16.9 USD/GJ
        assert operating == pytest.approx(kW * 3600 * 8000 / 1e6 * 16.9 / 1000, abs=0.05)


def test_cstr_and_heat_exchanger():
    from idaes.models.properties.examples.saponification_thermo import (
        SaponificationParameterBlock)
    from idaes.models.properties.examples.saponification_reactions import (
        SaponificationReactionParameterBlock)

    def reactor():
        m = ConcreteModel()
        m.fs = FlowsheetBlock(dynamic=False)
        m.fs.p = SaponificationParameterBlock()
        m.fs.r = SaponificationReactionParameterBlock(property_package=m.fs.p)
        m.fs.R = CSTR(property_package=m.fs.p, reaction_package=m.fs.r,
                      has_heat_transfer=True, has_heat_of_reaction=True,
                      has_pressure_change=False)
        _saponification_feed(m.fs.R.inlet, 303.15)
        m.fs.R.volume.fix(1.5)
        m.fs.R.heat_duty.fix(20000)
        m.fs.R.initialize()
        return m

    unit = ieco.cost_report(link2idaes(reactor))["units"]["fs.R"]
    x = math.log10(1.5)
    vessel = 10 ** (4.1052 + 0.5320 * x - 0.0005 * x * x) / 1000 * (2.25 + 1.82)
    assert unit["capital"] == pytest.approx(vessel * CEPCI / 397, abs=0.01)
    assert unit["operating"] > 0

    def exchanger():
        m = ConcreteModel()
        m.fs = FlowsheetBlock(dynamic=False)
        m.fs.p = SaponificationParameterBlock()
        m.fs.E = HeatExchanger(hot_side={"property_package": m.fs.p},
                               cold_side={"property_package": m.fs.p})
        _saponification_feed(m.fs.E.hot_side_inlet, 320)
        _saponification_feed(m.fs.E.cold_side_inlet, 300)
        m.fs.E.cold_side_inlet.flow_vol.fix(2e-3)  # equal flows make the LMTD 0/0
        m.fs.E.area.fix(25)
        m.fs.E.overall_heat_transfer_coefficient.fix(500)
        m.fs.E.initialize()
        return m

    model = link2idaes(exchanger)
    report = ieco.cost_report(model)
    assert not report["errors"], report["errors"]
    unit = report["units"]["fs.E"]
    assert unit["capital"] == pytest.approx(turton_hx(25, 0), abs=0.01)


# -- optimization -------------------------------------------------------------------
def _distance(model):
    """Smallest where a third of the feed is vapour."""
    return (model.m.fs.F101.vap_outlet.flow_mol[0] / 40 - 1 / 3) ** 2 + 0.01


VARIABLES = [{"path": T_OUT, "lb": 365, "ub": 372, "decimal": 3}]


@pytest.fixture(scope="module")
def target(flash):
    """Temperature giving 1/3 vapour, by bisection on the model."""
    low, high = 365.0, 372.0
    for _ in range(20):
        middle = (low + high) / 2
        flash.reset()
        flash.set(T_OUT, middle)
        assert flash.run() == 0
        if flash.get("fs.F101.vap_outlet.flow_mol[0]") > 40 / 3:
            high = middle
        else:
            low = middle
    return low


@pytest.mark.parametrize("method, iterations, tolerance", [
    ("pso", 8, 0.2), ("sa", 8, 0.5), ("bo", 25, 0.5), ("ipopt", 2, 0.01)])
def test_methods_find_the_target(flash, target, tmp_path, method, iterations, tolerance):
    result = optimize_idaes(flash, VARIABLES, _distance, method=method,
                            iterations=iterations, population=8, folder=str(tmp_path / "r"))
    assert result["best"]["variables"][T_OUT] == pytest.approx(target, abs=tolerance)
    # The model is left at the best point, and the input is fixed again
    assert flash.find(T_OUT).fixed
    assert flash.get(T_OUT) == pytest.approx(result["best"]["variables"][T_OUT], abs=1e-3)


def test_active_constraint(flash, target, tmp_path):
    """Least heat with at least a third as vapour: the limit is the answer."""
    limit = [{"path": "fs.F101.vap_outlet.flow_mol[0]", "lb": 40 / 3}]
    for method in ("ipopt", "pso"):
        result = optimize_idaes(
            flash, [dict(VARIABLES[0], decimal=6)],
            {"path": "fs.H101.heat_duty[0]", "units": "kW"}, limit,
            method=method, folder=str(tmp_path / method))
        assert result["best"]["variables"][T_OUT] == pytest.approx(target, abs=0.1)
        assert result["constraints"][limit[0]["path"]] >= 40 / 3 * (1 - 1e-5)


def test_maximize_goes_to_the_bound(flash, tmp_path):
    result = optimize_idaes(
        flash, VARIABLES, {"path": "fs.F101.vap_outlet.flow_mol[0]", "sense": "max"},
        method="ipopt", folder=str(tmp_path / "r"))
    assert result["at_bound"] == [T_OUT]
    assert result["best"]["variables"][T_OUT] == pytest.approx(372, abs=1e-3)


def test_ipopt_keeps_the_limit_despite_decimals(flash, tmp_path):
    """Rounding the optimum to whole degrees would break the constraint."""
    result = optimize_idaes(
        flash, [dict(VARIABLES[0], decimal=0)], {"path": "fs.H101.heat_duty[0]"},
        [{"path": "fs.F101.vap_outlet.flow_mol[0]", "lb": 40 / 3}],
        method="ipopt", folder=str(tmp_path / "r"))
    assert result["converged"]


def test_constraint_without_limit_is_refused(flash, tmp_path):
    with pytest.raises(ValueError, match="lb"):
        optimize_idaes(flash, VARIABLES, "TAC", [{"path": T_OUT, "min": 3}],
                       folder=str(tmp_path / "r"))


def test_failed_build_does_not_pass_off_the_old_flowsheet():
    model = link2idaes(FLASH, build_args={"feed_benzene": 0.5})
    with pytest.raises(Exception):
        model.rebuild(feed_benzene="wrong")
    assert model.build_args == {"feed_benzene": 0.5}
    assert model.rebuild(feed_benzene=0.4) == 0
    assert model.get("fs.H101.inlet.mole_frac_comp[0,benzene]") == pytest.approx(0.4)


def test_impossible_constraint_is_reported(flash, tmp_path):
    result = optimize_idaes(
        flash, VARIABLES, "TAC", [{"path": "fs.F101.vap_outlet.flow_mol[0]", "lb": 41}],
        iterations=2, population=3, folder=str(tmp_path / "r"))
    assert result["converged"] is False and "best" not in result


def test_nsga2_front_is_not_dominated(flash, tmp_path):
    result = optimize_idaes(
        flash, VARIABLES, ["TAC", {"function": "benzene_in_vapour", "sense": "max"}],
        method="nsga2", iterations=3, population=6, folder=str(tmp_path / "r"))
    points = [tuple(p["objectives"].values()) for p in result["pareto"]]
    assert len(points) > 1
    for tac, product in points:
        assert not any(t <= tac and b >= product and (t, b) != (tac, product)
                       for t, b in points)


def test_ipopt_refuses_tac_and_old_results_are_kept(flash, tmp_path):
    with pytest.raises(ValueError, match="smooth"):
        optimize_idaes(flash, VARIABLES, "TAC", method="ipopt", folder=str(tmp_path / "r"))
    (tmp_path / "old.csv").write_text("keep")
    with pytest.raises(FileExistsError):
        optimize_idaes(flash, VARIABLES, "TAC", folder=str(tmp_path))


# -- command line and Aspen -----------------------------------------------------------
def _cli(*args):
    done = subprocess.run([sys.executable, "-m", "Pynotes.Idaes_cli", *args],
                          cwd=ROOT, capture_output=True, text=True)
    return done.returncode, json.loads(done.stdout)


def test_command_line():
    code, out = _cli("run", FLASH, "--set", f"{T_OUT}=94 degC", "--get", f"{T_OUT} degC")
    assert code == 0 and out["values"][f"{T_OUT} degC"] == pytest.approx(94)
    code, out = _cli("run", FLASH, "--set", "fs.wrong=1")
    assert code == 2 and "Nothing" in out["error"]


def test_aspen_module_still_loads_without_idaes():
    """As the Aspen examples use it: both the repository and Pynotes/ on the path."""
    code = (
        "import sys, types\n"
        "for n in ('win32com', 'win32com.client'): sys.modules[n] = types.ModuleType(n)\n"
        "sys.modules['win32com'].client = sys.modules['win32com.client']\n"
        "sys.modules['idaes'] = None\n"
        "from Pynotes.Aspen_commander import link2aspen, TAC_cal, Aspen_saving\n"
        "from Pynotes.Pso import PSO, optimize\n")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([ROOT, os.path.join(ROOT, "Pynotes")]))
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

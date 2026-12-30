"""PyNOTES against results that IDAES publishes. Needs idaes-pse and IPOPT.

Three kinds of check, because the two packages use different cost correlations:
  1. Process values: the flowsheets of the IDAES documentation give the published duties and
     flows after linking, and the published operating cost follows from the duties that
     PyNOTES reads, with the prices and hours of the IDAES example.
  2. Exchanger areas: those of PyNOTES equal the areas of an IDAES HeatExchanger that has the
     utility, from steam tables, on its other side.
  3. Purchase costs: Economics.py (Turton) and idaes.models.costing.SSLW (Seider) are two
     textbooks, so they agree in size only. The limits are there to catch a wrong unit.

The published flowsheets are in another package: pip install idaes-examples --no-deps
Without it those tests are skipped.
"""
import importlib.util
import math
import os
import sys

import pytest

pytest.importorskip("idaes")
from pyomo.environ import (
    Block, ConcreteModel, Constraint, Param, check_optimal_termination, units as u, value,
)
from pyomo.contrib.incidence_analysis import solve_strongly_connected_components

from idaes.core import FlowsheetBlock, UnitModelBlock, UnitModelCostingBlock
from idaes.core.solvers import get_solver
from idaes.models.costing import SSLW
from idaes.models.properties import iapws95
from idaes.models.properties.activity_coeff_models.BTX_activity_coeff_VLE import (
    BTXParameterBlock,
)
from idaes.models.unit_models import HeatExchanger
from idaes.models.unit_models.heat_exchanger import delta_temperature_lmtd_callback
from idaes.models_extra.column_models import TrayColumn
from idaes.models_extra.column_models.condenser import CondenserType, TemperatureSpec

from Pynotes import Economics as eco
from Pynotes import Idaes_economics as ieco
from Pynotes.Idaes_commander import link2idaes

YEAR = 365 * 24 * 3600  # s, as in the IDAES examples; PyNOTES uses 8000 h


# -- 1. published flowsheets --------------------------------------------------------
@pytest.fixture(scope="module")
def published():
    """The module of flowsheets behind the IDAES page 'HDA Flowsheet Costing'."""
    if importlib.util.find_spec("idaes_examples") is None:
        pytest.skip("idaes-examples is not installed")
    root = list(importlib.util.find_spec("idaes_examples").submodule_search_locations)[0]
    sys.path.append(os.path.join(root, "notebooks", "docs", "flowsheets"))
    return importlib.import_module("hda_flowsheets_for_costing_notebook")


def test_hda_with_two_flashes(published):
    model = link2idaes(published.hda_with_flash(tee=False))
    assert model.status == 0
    duty = {n: model.get(f"fs.{n}.heat_duty[0]", "kW") for n in ("H101", "F101", "F102", "R101")}
    assert duty["F101"] == pytest.approx(-70.343, abs=1e-3)  # printed in the documentation
    # Prices of the page, USD/J
    cooling = -(duty["F101"] + duty["R101"]) * 1000 * 0.212e-7 * YEAR
    heating = (duty["H101"] * 2.2e-7 + duty["F102"] * 1.9e-7) * 1000 * YEAR
    assert cooling == pytest.approx(47028.803, abs=0.01)
    assert heating == pytest.approx(372093.536, abs=0.01)

    report = ieco.cost_report(model)
    # H101 heats to 327 degC. IDAES prices a fired heater there; PyNOTES has only steam
    assert set(report["errors"]) == {"fs.H101"} and report["TAC"] is None
    assert set(report["uncosted"]) == {"fs.R101"}
    # The recycle compressor of this example has no pressure rise
    assert report["units"]["fs.C101"]["capital"] == report["units"]["fs.C101"]["Nnp"] == 0
    # The rest with the prices of PyNOTES: cooling water, and steam at 120 degC
    assert report["units"]["fs.F101"]["operating"] == pytest.approx(
        -duty["F101"] * 28.8 * 0.378 / 1000, abs=0.01)
    assert report["units"]["fs.F102"]["operating"] == pytest.approx(
        duty["F102"] * 28.8 * 4.11 / 1000, abs=0.01)


def test_hda_with_distillation(published):
    model = link2idaes(published.hda_with_distillation(tee=False))
    assert model.status == 0
    assert model.get("fs.D101.condenser.distillate.flow_mol[0]") == pytest.approx(0.161969, rel=1e-5)
    assert model.get("fs.D101.condenser.distillate.mole_frac_comp[0,benzene]") == pytest.approx(
        0.894916, rel=1e-5)
    units = ieco.cost_report(model)["units"]
    column = units["fs.D101"]["size"]
    assert any("priced as 0.3 m" in note for note in units["fs.D101"]["notes"])
    heating = (model.get("fs.H101.heat_duty[0]") * 2.2e-7
               + units["fs.H102"]["size"]["duty_kW"] * 1000 * 1.2e-7
               + column["reboiler_kW"] * 1000 * 1.9e-7)
    cooling = -(units["fs.F101"]["size"]["duty_kW"] * 1000 * 0.25e-7
                + column["condenser_kW"] * 1000 * 0.2e-7)
    assert (heating + cooling) * YEAR == pytest.approx(427596.731, abs=0.01)


def test_column_of_the_idaes_tests():
    """Expected flows and temperatures: idaes/models_extra/column_models/tests/test_tray_column.py"""
    def build():
        m = ConcreteModel()
        m.fs = FlowsheetBlock(dynamic=False)
        m.fs.p = BTXParameterBlock(valid_phase=("Liq", "Vap"), activity_coeff_model="Ideal")
        m.fs.D = TrayColumn(
            number_of_trays=10, feed_tray_location=5, property_package=m.fs.p,
            condenser_type=CondenserType.totalCondenser,
            condenser_temperature_spec=TemperatureSpec.atBubblePoint)
        for name, number in (("flow_mol", 40), ("temperature", 368), ("pressure", 101325)):
            getattr(m.fs.D.feed, name).fix(number)
        m.fs.D.feed.mole_frac_comp[0, "benzene"].fix(0.5)
        m.fs.D.feed.mole_frac_comp[0, "toluene"].fix(0.5)
        m.fs.D.condenser.reflux_ratio.fix(1.4)
        m.fs.D.condenser.condenser_pressure.fix(101325)
        m.fs.D.reboiler.boilup_ratio.fix(1.3)
        m.fs.D.initialize()
        return m

    model = link2idaes(build)
    assert model.status == 0
    D = model.get("fs.D.condenser.distillate.flow_mol[0]")
    x = model.get("fs.D.condenser.distillate.mole_frac_comp[0,benzene]")
    assert (D, x) == pytest.approx((18.978, 0.8882), rel=1e-2)
    unit = ieco.cost_report(model)["units"]["fs.D"]
    size = unit["size"]
    assert size["Ttop_C"] == pytest.approx(355.642 - 273.15, abs=0.04)
    assert size["Tbottom_C"] == pytest.approx(377.337 - 273.15, abs=0.04)
    # All overhead vapour condenses; heats of vaporization at the boiling points, kJ/mol
    by_hand = D * (1 + 1.4) * (x * 30.7 + (1 - x) * 33.2)
    assert -size["condenser_kW"] == pytest.approx(by_hand, rel=0.04)
    # Cooling water at 0.378 USD/GJ and steam of 120 degC at 4.11 USD/GJ, 8000 h
    assert unit["operating"] == pytest.approx(
        0.0288 * (-size["condenser_kW"] * 0.378 + size["reboiler_kW"] * 4.11), abs=0.02)


# -- 2. areas ---------------------------------------------------------------------------
def _idaes_area(hot, cold, duty_kW, U):
    """Counter-current area in m2 of an exchanger with water on both sides.

    hot, cold: (inlet, outlet) in degC, or 'condensing' for steam at 120 degC.
    """
    m = ConcreteModel()
    m.fs = FlowsheetBlock(dynamic=False)
    m.fs.p = iapws95.Iapws95ParameterBlock()
    m.fs.E = HeatExchanger(hot_side={"property_package": m.fs.p},
                           cold_side={"property_package": m.fs.p},
                           delta_temperature_callback=delta_temperature_lmtd_callback)

    def enthalpy(T):
        return value(iapws95.htpx(T=(T + 273.15) * u.K, P=1e6 * u.Pa))

    for side, ends in ((m.fs.E.hot_side_inlet, hot), (m.fs.E.cold_side_inlet, cold)):
        if ends == "condensing":
            P = 198670.0  # Pa, steam table at 120 degC
            vapour, liquid = (value(iapws95.htpx(x=q, P=P * u.Pa)) for q in (1, 0))
            flow, h = duty_kW * 1000 / (vapour - liquid), vapour
        else:
            P, h = 1e6, enthalpy(ends[0])
            flow = duty_kW * 1000 / abs(enthalpy(ends[1]) - h)
        side.flow_mol.fix(flow)
        side.enth_mol.fix(h)
        side.pressure.fix(P)
    m.fs.E.overall_heat_transfer_coefficient.fix(U * 1000)
    m.fs.E.area.fix(duty_kW / U / 30)  # start from a difference of 30 K
    m.fs.E.initialize()
    m.fs.E.area.unfix()
    m.fs.E.heat_duty.fix(duty_kW * 1000)
    assert check_optimal_termination(get_solver().solve(m))
    return value(m.fs.E.area)


@pytest.mark.parametrize("Ti, To, duty", [(100, 60, 500), (75, 50, 2000), (125, 48, 300)])
def test_cooler_area_against_an_idaes_exchanger(Ti, To, duty):
    area = _idaes_area((Ti, To), (30, 40), duty, 0.852)
    assert ieco._utility_exchanger(Ti, To, -duty, 0, 500, [])[2] == pytest.approx(area, rel=2e-3)


@pytest.mark.parametrize("Ti, To, duty", [(25, 95, 700), (40, 105, 1500)])
def test_heater_area_against_an_idaes_exchanger(Ti, To, duty):
    area = _idaes_area("condensing", (Ti, To), duty, 0.568)
    assert ieco._utility_exchanger(Ti, To, duty, 0, 500, [])[2] == pytest.approx(area, rel=2e-3)


# -- 3. purchase costs ------------------------------------------------------------------
INDEX = 500  # CEPCI of both sides


def _sslw(method, sizes, **choices):
    """Purchase cost in kUSD by the costing library of IDAES."""
    m = ConcreteModel()
    m.fs = FlowsheetBlock(dynamic=False)
    m.fs.costing = SSLW.SSLWCosting()
    m.fs.U = UnitModelBlock()
    sizes(m.fs.U)
    m.fs.U.costing = UnitModelCostingBlock(
        flowsheet_costing_block=m.fs.costing, costing_method=method,
        costing_method_arguments=choices)
    m.fs.U.costing.initialize()
    solve_strongly_connected_components(m)
    for c in m.component_data_objects(Constraint, active=True):
        assert value(c.body) == pytest.approx(value(c.upper), rel=1e-6, abs=1e-6)
    return value(u.convert(m.fs.U.costing.capital_cost, to_units=u.USD_CE500)) / 1000


def _sslw_exchanger(area, bara, hx_type, material, length):
    def sizes(unit):
        unit.area = Param(initialize=area, units=u.m**2)
        unit.hot_side = Block()
        unit.hot_side.properties_in = Block([0])
        unit.hot_side.properties_in[0].pressure = Param(initialize=bara, units=u.bar)

    return _sslw(SSLW.SSLWCostingData.cost_heat_exchanger, sizes, hx_type=hx_type,
                 material_type=material, tube_length=length)


def _sslw_carbon_steel(area, barg=0.0):
    return _sslw_exchanger(area, barg + 1.01325, SSLW.HXType.fixed_head,
                           SSLW.HXMaterial.CarbonSteelCarbonSteel, SSLW.HXTubeLength.TwentyFoot)


def test_this_file_calls_the_idaes_library_correctly():
    """The known case of idaes/models/costing/tests/test_SSLW.py: 476063 USD of 2018."""
    cost = _sslw_exchanger(1000, 2 * 1.01325, SSLW.HXType.Utube,
                           SSLW.HXMaterial.StainlessSteelStainlessSteel,
                           SSLW.HXTubeLength.TwelveFoot)
    assert cost * 603.1 / 500 == pytest.approx(476.063, rel=1e-5)


@pytest.mark.parametrize("area", [20, 50, 100, 200])
def test_exchanger_purchase_cost(area):
    purchase = eco.heatx(area, 0, INDEX)[0] / (1.63 + 1.66)
    assert 0.7 < purchase / _sslw_carbon_steel(area) < 1.3


@pytest.mark.parametrize("barg", [10, 20, 40])
def test_exchanger_pressure_factor(barg):
    ratio = eco.heatx(200, barg, INDEX)[0] / eco.heatx(200, 0, INDEX)[0]
    turton = (ratio * (1.63 + 1.66) - 1.63) / 1.66
    seider = _sslw_carbon_steel(200, barg) / _sslw_carbon_steel(200)
    assert turton == pytest.approx(seider, rel=0.03)


@pytest.mark.parametrize("diameter, trays", [(1, 20), (1.5, 30), (2, 30), (3, 40)])
def test_column_purchase_cost(diameter, trays):
    height = trays * 0.6096 * 1.2
    shell = eco.flash(math.pi / 4 * diameter**2 * height, diameter, 0, 1, INDEX)[0]
    both = eco.column(diameter, trays, 60, 100, 0, 0, 0, INDEX)[0]

    def sizes(unit):
        unit.diameter = Param(initialize=diameter, units=u.m)
        unit.length = Param(initialize=height, units=u.m)

    seider = _sslw(SSLW.SSLWCostingData.cost_vessel, sizes, vertical=True, number_of_trays=trays,
                   shell_thickness=0.375 * u.inch, aspect_ratio_range=2)
    # The shell has a bare module factor of 2.25 + 1.82, the trays of 1
    assert 0.5 < (shell / (2.25 + 1.82) + both - shell) / seider < 2


@pytest.mark.parametrize("kW", [50, 100, 300, 449, 451, 1000, 2000, 2900])
def test_centrifugal_compressor_purchase_cost(kW):
    horsepower = kW / 0.7457
    # Seider, as in SSLW.cost_compressor: centrifugal, electric motor included, carbon steel
    seider = math.exp(7.58 + 0.8 * math.log(horsepower)) / 1000
    assert 0.4 < eco.compressor(kW, INDEX)[0] / 2.7 / seider < 2

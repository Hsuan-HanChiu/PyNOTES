"""Total annual cost of an IDAES flowsheet, using the correlations in Economics.py.

This is the IDAES counterpart of Get_variable.py + TAC_cal in Aspen_commander.py.
Costs are in kUSD (capital) and kUSD/year (operating, 8000 h/year), as for Aspen.

Exchanger areas are calculated here and priced with Economics.heatx, the correlation
that Economics.py uses everywhere, for these reasons:
  - The area belongs in the report, and exchanger() and column() do not return it.
  - exchanger() has no result when the LMTD is 0/0, such as a boiling pure component.
  - column() prices a reboiler below 10 m2 with the tray area.
"""
import logging
import math

import numpy as np
from pyomo.environ import units as pyunits, value

from idaes.models.unit_models.cstr import CSTRData
from idaes.models.unit_models.flash import FlashData
from idaes.models.unit_models.heat_exchanger import HeatExchangerData
from idaes.models.unit_models.heat_exchanger_ntu import HeatExchangerNTUData
from idaes.models.unit_models.heater import HeaterData
from idaes.models.unit_models.plug_flow_reactor import PFRData
from idaes.models.unit_models.pressure_changer import PressureChangerData, ThermodynamicAssumption
from idaes.models_extra.column_models.tray_column import TrayColumnData

from . import Economics as eco
from . import Report
from . import Units as units
from .Idaes_commander import to_units

log = logging.getLogger(__name__)

U_COOL, U_HEAT = 0.852, 0.568  # kW/m2/K, the values used in Economics.py
FREE_UNITS = (
    "Mixer", "Separator", "Feed", "FeedFlash", "Product", "StateJunction",
    "Translator", "StreamScaler",
)
DEFAULTS = {
    "CEPCI": 821.1,               # 2022 Sep, as in Aspen_commander.TAC_cal
    "payback": 3,                 # years, as in Aspen_commander.TAC_cal
    "flash_residence_min": 5,     # minutes, as in Aspen_commander.TAC_cal
    "column_f_factor": 1.2,       # Pa^0.5, vapour load used to size a column diameter
    "column_diameter": None,      # m; a number, or {unit name: number}, replaces the sizing
    "liquid_density": 800.0,      # kg/m3, used only if the model has no liquid density
}


class CostingError(Exception):
    """A unit is outside the range that the correlations can price."""


# -- process data in the units of Economics.py ---------------------------------
def _degC(state):
    return to_units(state.temperature, units.TEMPERATURE_C)


def _barg(state):
    return to_units(state.pressure, units.PRESSURE_BARG)


def _kW(var):
    return to_units(var, units.POWER_KW)


def _built(state, name):
    """A property only if the model already has it. Touching a missing one would add it."""
    return state.component(name)


def _mw(state):
    """Mixture molar mass in kg/mol, from overall composition."""
    fractions = _built(state, "mole_frac_comp")
    params = state.params
    total = 0.0
    for comp in fractions:
        table = params.component("mw_comp")
        mw = table[comp] if table is not None else params.get_component(comp).mw
        total += value(fractions[comp]) * to_units(mw, pyunits.kg / pyunits.mol)
    return total


def _phase_flow(state, phase):
    """Molar flow of a phase in mol/s."""
    flow = _built(state, "flow_mol_phase")
    if flow is not None and phase in flow:
        return to_units(flow[phase], pyunits.mol / pyunits.s)
    parts = _built(state, "flow_mol_phase_comp")
    if parts is not None:
        return sum(to_units(parts[k], pyunits.mol / pyunits.s) for k in parts if k[0] == phase)
    raise CostingError(f"{state.name} has no {phase} phase flow, so the vessel cannot be sized")


def _vapour_volume(state, flow):
    """m3/s, ideal gas."""
    kelvin = to_units(state.temperature, pyunits.K)
    return flow * 8.314462618 * kelvin / to_units(state.pressure, pyunits.Pa)


def _liquid_volume(state, flow, options, notes):
    """m3/s."""
    density = _built(state, "dens_mol_phase")
    if density is not None and "Liq" in density:
        return flow / to_units(density["Liq"], pyunits.mol / pyunits.m**3)
    notes.append(f"liquid density assumed {options['liquid_density']:g} kg/m3")
    return flow * _mw(state) / options["liquid_density"]


# -- heat exchange with utilities ---------------------------------------------
def _lmtd(d1, d2):
    if min(d1, d2) <= 0:
        raise CostingError("temperature cross with the utility")
    return d1 if math.isclose(d1, d2, rel_tol=1e-6) else (d1 - d2) / math.log(d1 / d2)


def _cooling_lmtd(Ti, To):
    """Utility levels and temperatures as in Economics.exchanger."""
    for limit, level in ((264, 254), (194, 184), (170, 160), (130, 120)):
        if To >= limit:
            return To - level                       # steam generation
    if To >= 47:
        return _lmtd(Ti - 40, To - 30)              # cooling water
    if To >= 16:
        return _lmtd(Ti - 15, To - 5)               # chilled water
    if To >= -17:
        return _lmtd(Ti + 19, To + 20)              # NH3
    if To >= -46:
        return _lmtd(Ti + 48, To + 49)              # propylene
    raise CostingError(f"no cooling utility below -46 degC (outlet {To:.1f} degC)")


def _heating_lmtd(Ti, To):
    for limit, steam in ((174, 254), (150, 184), (110, 160), (-1e9, 120)):
        if To > limit:
            return _lmtd(steam - Ti, steam - To)
    raise AssertionError


def _hx_capital(area, P, CEPCI, notes):
    if area > 1000:
        notes.append(f"area {area:.0f} m2 is above the 1000 m2 limit of the correlation")
    if area < 1:
        notes.append(f"area {area:.2g} m2 priced as 1 m2")
    return eco.heatx(max(area, 1.0), P, CEPCI)[0]


def _utility_exchanger(T1, T2, Q, P, CEPCI, notes):
    """Capital, operating cost and area of a heater or cooler using a utility."""
    if abs(Q) < 1e-6:
        return 0.0, 0.0, 0.0
    cold, hot = min(T1, T2), max(T1, T2)
    if Q < 0:
        area = -Q / U_COOL / _cooling_lmtd(hot, cold)
        operating = eco.exchanger(cold + 1, cold, Q, P, CEPCI)[1]
    else:
        area = Q / U_HEAT / _heating_lmtd(cold, hot)
        operating = eco.exchanger(hot - 1, hot, Q, P, CEPCI)[1]
    return _hx_capital(area, P, CEPCI, notes), operating, area


# -- one function per kind of unit: returns (capital, operating, size data) -----
def _volumes(volume, largest):
    count = max(1, math.ceil(volume / largest))
    return count, volume / count


def _cv_ends(unit, t):
    cv = unit.control_volume
    return cv.properties_in[t], cv.properties_out[t]


def _cost_heater(unit, t, o, notes):
    inlet, outlet = _cv_ends(unit, t)
    Q, Ti, To = _kW(unit.heat_duty[t]), _degC(inlet), _degC(outlet)
    cap, op, area = _utility_exchanger(Ti, To, Q, _barg(outlet), o["CEPCI"], notes)
    return cap, op, {"duty_kW": Q, "area_m2": area, "Tin_C": Ti, "Tout_C": To}


def _cost_flash(unit, t, o, notes):
    _, outlet = _cv_ends(unit, t)
    vapour = _vapour_volume(outlet, _phase_flow(outlet, "Vap"))
    liquid = _liquid_volume(outlet, _phase_flow(outlet, "Liq"), o, notes)
    # Same sizing rule as getvar_flash: the smaller volume flow, half-full vessel
    count, V = _volumes(min(vapour, liquid) * 60 * o["flash_residence_min"] * 2, 520)
    if V < 0.3:
        notes.append(f"volume {V:.2g} m3 priced as 0.3 m3")
        V = 0.3
    D = (V * 2 / np.pi) ** (1 / 3)
    cap = eco.flash(V, D, _barg(outlet), count, o["CEPCI"])[0]
    data = {"volume_m3": V, "diameter_m": D, "vessels": count}
    # Economics.flash leaves heating and cooling to a separate exchanger
    if unit.component("heat_duty") is not None:
        hx_cap, op, hx = _cost_heater(unit, t, o, notes)
        return cap + hx_cap, op, {**data, **hx}
    return cap, 0.0, data


def _cost_heat_exchanger(unit, t, o, notes):
    area = to_units(unit.area, units.AREA_M2)
    sides = (unit.hot_side, unit.cold_side)
    P = max(_barg(s) for side in sides for s in (side.properties_in[t], side.properties_out[t]))
    return _hx_capital(area, P, o["CEPCI"], notes), 0.0, {"area_m2": area}


def _cost_cstr(unit, t, o, notes):
    _, outlet = _cv_ends(unit, t)
    count, V = _volumes(to_units(unit.volume[t], units.VOLUME_M3), 35)
    D = (V * 2 / np.pi) ** (1 / 3)
    Q = _kW(unit.heat_duty[t]) if unit.component("heat_duty") is not None else 0.0
    T = _degC(outlet)
    if (Q > 0 and T >= 254) or (Q < 0 and T < -46):
        raise CostingError(f"no utility for a reactor at {T:.0f} degC")
    vessel, op = eco.reactor(V, D, T, T, _barg(outlet), Q, count, "CSTR", o["CEPCI"])
    return vessel, op, {"volume_m3": V, "vessels": count, "duty_kW": Q}


def _cost_pfr(unit, t, o, notes):
    """One vessel, as for RPLUG of Aspen Plus. The duty is DUTY of a case (Idaes_case.py)."""
    cv = unit.control_volume
    first, last = (cv.properties[t, x] for x in (cv.length_domain.first(),
                                                 cv.length_domain.last()))
    V = to_units(unit.volume, pyunits.m**3)
    D = math.sqrt(4 * V / to_units(unit.length, pyunits.m) / np.pi)
    if unit.config.has_heat_transfer:
        if unit.component("DUTY") is None:
            raise CostingError("the duty of this PFR is not known")
        Q = _kW(unit.DUTY)
    else:
        Q = 0.0
    if abs(Q) < 1e-6:
        Q = 0.0
    Ti, T = _degC(first), _degC(last)
    if (Q > 0 and T >= 254) or (Q < 0 and T < -46):
        raise CostingError(f"no utility for a reactor at {T:.0f} degC")
    if Q:
        notes.append("the duty is priced at the temperature of the outlet")
        Ti = T
    vessel, op = eco.reactor(V, D, Ti, T, _barg(last), Q, 1, "PFR", o["CEPCI"])
    return vessel, op, {"volume_m3": V, "diameter_m": D, "vessels": 1, "duty_kW": Q}


def _cost_compressor(unit, t, o, notes):
    W = _kW(unit.work_mechanical[t])
    if W < 0:
        raise CostingError("the compressor delivers work; it is running as a turbine")
    if W < 1e-6:
        return 0.0, 0.0, {"work_kW": W, "machines": 0}
    count = max(1, math.floor(W / 3000) + 1)
    if count > 1:
        notes.append(f"{W:.0f} kW split over {count} machines below 3000 kW")
    if W / count < 18:
        notes.append("priced as 18 kW, the smallest size of the correlation")
    cap, op = eco.compressor(W, o["CEPCI"])
    return cap, op, {"work_kW": W, "machines": count}


def _cost_pump(unit, t, o, notes):
    W = _kW(unit.work_mechanical[t])
    if W < 0:
        raise CostingError("the pump delivers work; it is running as a turbine")
    if W < 1:
        notes.append("priced as 1 kW, the smallest size of the correlation")
    cap, op = eco.pump(W, _barg(_cv_ends(unit, t)[1]), o["CEPCI"])
    return cap, op, {"work_kW": W, "pumps": max(1, math.ceil(W / 300))}


def _cost_column(unit, t, o, notes):
    trays = unit.config.number_of_trays
    top = unit.condenser.control_volume.properties_in[t]
    top_out = unit.condenser.control_volume.properties_out[t]
    bottom = unit.reboiler.control_volume.properties_out[t]
    given = o["column_diameter"]
    if isinstance(given, dict):
        given = given.get(unit.name)
    if given is None:
        # Diameter from the vapour load F = u*sqrt(rho); the larger of top and bottom
        sizes = []
        for state, flow in (
            (top, to_units(top.flow_mol, pyunits.mol / pyunits.s)),
            (bottom, _phase_flow(bottom, "Vap")),
        ):
            volume = _vapour_volume(state, flow)
            rho = flow * _mw(state) / volume
            sizes.append(math.sqrt(4 * volume * math.sqrt(rho) / o["column_f_factor"] / np.pi))
        D = max(sizes)
        notes.append(f"diameter sized with F-factor {o['column_f_factor']:g} Pa^0.5")
    else:
        D = float(given)
    if D < 0.3:
        notes.append(f"diameter {D:.2g} m priced as 0.3 m")
    P, CEPCI = _barg(top_out), o["CEPCI"]
    Tt, Tb = _degC(top_out), _degC(bottom)
    Qc, Qr = _kW(unit.condenser.heat_duty[t]), _kW(unit.reboiler.heat_duty[t])
    if Tb >= 264 or Tt < -46:
        raise CostingError(f"no utility for column temperatures {Tt:.0f}/{Tb:.0f} degC")
    tower = eco.column(D, trays, Tt, Tb, 0, 0, P, CEPCI)[0]
    op = eco.column(D, trays, Tt, Tb, Qc, Qr, P, CEPCI)[1]
    # Condenser and reboiler at constant process temperature, as in Economics.column
    Ac = -Qc / U_COOL / _cooling_lmtd(Tt, Tt)
    Ar = Qr / U_HEAT / _heating_lmtd(Tb, Tb)
    cap = tower + _hx_capital(Ac, P, CEPCI, notes) + _hx_capital(Ar, P, CEPCI, notes)
    return cap, op, {
        "diameter_m": D, "trays": trays, "Ttop_C": Tt, "Tbottom_C": Tb,
        "condenser_kW": Qc, "reboiler_kW": Qr, "condenser_m2": Ac, "reboiler_m2": Ar,
    }


def cost_report(model, **options):
    """Cost every unit of a solved flowsheet.

    Args:
        model (IdaesModel): From Idaes_commander.link2idaes, converged
        options: Any of DEFAULTS (CEPCI, payback, column_diameter, ...)

    Returns:
        Dict: The report described in Report.py, the same as for Aspen Plus
    """
    unknown = set(options) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown costing options {sorted(unknown)}; valid: {sorted(DEFAULTS)}")
    o = {**DEFAULTS, **options}
    report = {"units": {}, "uncosted": {}, "errors": {}}
    if model.status != 0:
        report["errors"]["flowsheet"] = f"not converged ({model.message})"
    for name, unit in ([] if report["errors"] else model.units()):
        t, notes = unit.flowsheet().time.first(), []
        kind = type(unit).__name__.replace("Scalar", "", 1).lstrip("_")
        if kind in FREE_UNITS:
            continue
        try:
            if isinstance(unit, TrayColumnData):
                result, sort = _cost_column(unit, t, o, notes), "column"
            elif isinstance(unit, FlashData):
                result, sort = _cost_flash(unit, t, o, notes), "vessel"
            elif isinstance(unit, (HeatExchangerData, HeatExchangerNTUData)):
                result, sort = _cost_heat_exchanger(unit, t, o, notes), "exchanger"
            elif isinstance(unit, HeaterData):
                result, sort = _cost_heater(unit, t, o, notes), "utility exchanger"
            elif isinstance(unit, CSTRData):
                result, sort = _cost_cstr(unit, t, o, notes), "reactor"
            elif isinstance(unit, PFRData):
                result, sort = _cost_pfr(unit, t, o, notes), "reactor"
            elif isinstance(unit, PressureChangerData) and unit.config.compressor:
                pump = unit.config.thermodynamic_assumption == ThermodynamicAssumption.pump
                result = (_cost_pump if pump else _cost_compressor)(unit, t, o, notes)
                sort = "pump" if pump else "compressor"
            else:
                result = None
                report["uncosted"][name] = f"Economics.py has no correlation for {kind}"
                cv = unit.component("control_volume")
                if (unit.component("heat_duty") is not None
                        and cv is not None and hasattr(cv, "properties_in")):
                    result, sort = _cost_heater(unit, t, o, notes), "utility exchanger"
                    report["uncosted"][name] += "; only its heating or cooling is priced"
            if result is None:
                continue
            capital, operating, data = result
            if not (math.isfinite(capital) and math.isfinite(operating)):
                raise CostingError("the correlation gave no finite cost")
        except (CostingError, ArithmeticError) as err:
            report["errors"][name] = str(err)
            continue
        report["units"][name] = {
            "type": kind, "capital": float(capital), "operating": float(operating),
            "size": {k: float(v) for k, v in data.items()}, "notes": notes,
            # A heater, or the heater of a flash vessel, only counts if it has a duty
            "Nnp": (int(abs(data.get("duty_kW", 0)) > 1e-6)
                    if sort in ("vessel", "utility exchanger") else Report.operated(sort, data)),
        }
    return Report.finish(report, o)


def TAC_cal(model, **options):
    """Total annual cost in kUSD/year. Same meaning as Aspen_commander.TAC_cal."""
    report = cost_report(model, **options)
    if report["errors"]:
        raise CostingError("; ".join(f"{k}: {v}" for k, v in report["errors"].items()))
    for name, reason in report["uncosted"].items():
        log.warning("TAC leaves out %s: %s", name, reason)
    return report["TAC"]

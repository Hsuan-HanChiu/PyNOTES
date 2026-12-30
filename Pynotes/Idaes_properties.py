"""Property packages for IDAES, made from a list of component names.

This plays the part of the databank and the property method of Aspen Plus. The data come
from the `chemicals` package, which carries published tables:

    vapour pressure         Perry's Handbook 8th ed., Table 2-8    (DIPPR 101)
    heat of vaporization    Perry's Handbook 8th ed., Table 2-150  (DIPPR 106)
    liquid density          Perry's Handbook 8th ed., Table 2-32   (DIPPR 105); water: IAPWS-95, fitted
    ideal-gas heat capacity Poling et al., 5th ed., Appendix A
    formation enthalpy, critical data: the default source of `chemicals`

The enthalpy of an ideal liquid is that of the ideal gas minus the heat of vaporization.
The example package BT_ideal of IDAES is not used: its liquid heat capacities are
1000 times too small (J/kmol/K where kJ/kmol/K is meant), which changes column duties.
"""
import math

from pyomo.environ import Var, exp, log, sqrt, units as pyunits

from idaes.core import Component, LiquidPhase, PhaseType, VaporPhase
from idaes.core.util.misc import set_param_from_config
from idaes.models.properties.modular_properties.eos.ceos import Cubic, CubicType
from idaes.models.properties.modular_properties.eos.ideal import Ideal
from idaes.models.properties.modular_properties.phase_equil import SmoothVLE
from idaes.models.properties.modular_properties.phase_equil.bubble_dew import (
    IdealBubbleDew, LogBubbleDew,
)
from idaes.models.properties.modular_properties.phase_equil.forms import fugacity, log_fugacity
from idaes.models.properties.modular_properties.pure import RPP5
from idaes.models.properties.modular_properties.state_definitions import FTPx

GAS_ONLY_BELOW = 200  # K; a component with a lower critical temperature never condenses here
METHODS = ("IDEAL", "PENG-ROB")


class ComponentError(Exception):
    """A component is unknown or has no data. The message says which."""


# -- correlations that IDAES does not have --------------------------------------
def _parameters(cobj, name, unit_list):
    for i, unit in enumerate(unit_list, 1):
        cobj.add_component(f"{name}_coeff_{i}", Var(units=unit))
        set_param_from_config(cobj, param=f"{name}_coeff", index=str(i))


def _coefficients(cobj, name, count):
    return [getattr(cobj, f"{name}_coeff_{i}") for i in range(1, count + 1)]


def _below_critical(T, Tc):
    """1 - T/Tc, smoothly kept above zero so that a solver may pass Tc on its way."""
    x = 1 - T / Tc
    return 0.5 * (x + sqrt(x**2 + 1e-8))


class DIPPR101:
    """Vapour pressure in Pa: ln P = C1 + C2/T + C3 ln T + C4 T^C5."""

    class pressure_sat_comp:
        @staticmethod
        def build_parameters(cobj):
            _parameters(cobj, "pressure_sat_comp", [None] * 5)

        @staticmethod
        def return_log_expression(b, cobj, T, dT=False):
            c1, c2, c3, c4, c5 = _coefficients(cobj, "pressure_sat_comp", 5)
            t = T / pyunits.K
            if dT:
                return (-c2 / t**2 + c3 / t + c4 * c5 * t ** (c5 - 1)) / pyunits.K
            return c1 + c2 / t + c3 * log(t) + c4 * t**c5  # base unit of pressure is Pa

        @staticmethod
        def return_expression(b, cobj, T, dT=False):
            this = DIPPR101.pressure_sat_comp
            P = exp(this.return_log_expression(b, cobj, T)) * pyunits.Pa
            return P * this.return_log_expression(b, cobj, T, dT=True) if dT else P


class LiquidEnthalpy:
    """Ideal gas minus heat of vaporization, C1 (1-Tr)^(C2 + C3 Tr + C4 Tr^2)."""

    class enth_mol_liq_comp:
        @staticmethod
        def build_parameters(cobj):
            if not hasattr(cobj, "cp_mol_ig_comp_coeff_a0"):
                RPP5.enth_mol_ig_comp.build_parameters(cobj)
            _parameters(cobj, "enth_vap", [pyunits.J / pyunits.mol, None, None, None])

        @staticmethod
        def return_expression(b, cobj, T):
            c1, c2, c3, c4 = _coefficients(cobj, "enth_vap", 4)
            Tr = T / cobj.temperature_crit
            heat = c1 * _below_critical(T, cobj.temperature_crit) ** (c2 + c3 * Tr + c4 * Tr**2)
            return RPP5.enth_mol_ig_comp.return_expression(b, cobj, T) - heat


class DIPPR105:
    """Liquid density C1 / C2^(1 + (1-Tr)^C4)."""

    class dens_mol_liq_comp:
        @staticmethod
        def build_parameters(cobj):
            _parameters(cobj, "dens_mol_liq_comp",
                        [pyunits.mol / pyunits.m**3, None, pyunits.K, None])

        @staticmethod
        def return_expression(b, cobj, T):
            c1, c2, c3, c4 = _coefficients(cobj, "dens_mol_liq_comp", 4)
            return c1 / c2 ** (1 + _below_critical(T, c3) ** c4)


# -- data --------------------------------------------------------------------------
def _water_density():
    """DIPPR 105 coefficients fitted to IAPWS-95 between 0 and 200 degC (within 1.5 %)."""
    import numpy as np
    from chemicals.iapws import iapws95_rhol_sat

    Tc, T = 647.096, np.linspace(274, 473, 80)
    logs = np.log([iapws95_rhol_sat(t) / 0.01801528 for t in T])
    fits = []
    for c4 in np.arange(0.1, 0.6, 0.005):   # linear in the other two for a given C4
        A = np.column_stack([np.ones_like(T), -(1 + (1 - T / Tc) ** c4)])
        (a, b), *_ = np.linalg.lstsq(A, logs, rcond=None)
        fits.append((np.abs(A @ (a, b) - logs).max(), math.exp(a), math.exp(b), Tc, float(c4)))
    return min(fits)[1:]


def component_data(name):
    """Constants of one component as plain numbers in SI units with mol."""
    import chemicals
    from chemicals import heat_capacity, phase_change, vapor_pressure, volume

    try:
        cas = chemicals.CAS_from_any(name)
    except ValueError:
        raise ComponentError(f"Component '{name}' is not known; try another name or its "
                             "CAS number") from None
    heat_capacity._load_Cp_data()
    volume._load_rho_data()
    formation = chemicals.Hfg(cas)
    if formation is None:
        raise ComponentError(f"No formation enthalpy for '{name}'")
    data = {
        "cas": cas, "elements": chemicals.simple_formula_parser(
            chemicals.search_chemical(cas).formula),
        "mw": chemicals.MW(cas) / 1000, "Tc": chemicals.Tc(cas), "Pc": chemicals.Pc(cas),
        "omega": chemicals.omega(cas), "hf_gas": formation,
    }
    tables = {
        "cp_gas": (heat_capacity.Cp_data_Poling, ["a0", "a1", "a2", "a3", "a4"]),
        "psat": (vapor_pressure.Psat_data_Perrys2_8, ["C1", "C2", "C3", "C4", "C5"]),
        "hvap": (phase_change.phase_change_data_Perrys2_150, ["Tc", "C1", "C2", "C3", "C4"]),
        "rho": (volume.rho_data_Perry_8E_105_l, ["C1", "C2", "C3", "C4"]),
    }
    for key, (table, columns) in tables.items():
        if cas in table.index:
            data[key] = [float(table.at[cas, c]) for c in columns]
    if cas == "7732-18-5":
        data["rho"] = list(_water_density())
    data["gas_only"] = data["Tc"] is not None and data["Tc"] < GAS_ONLY_BELOW
    needed = ["cp_gas"] if data["gas_only"] else ["cp_gas", "psat", "hvap", "rho"]
    missing = [k for k in needed if k not in data or any(math.isnan(x) for x in data[k])]
    missing += [k for k in ("mw", "Tc", "Pc", "omega") if data[k] is None]
    if missing:
        raise ComponentError(f"No {', '.join(missing)} data for '{name}'")
    return data


def _component(data, method, phases):
    J_mol, none = pyunits.J / pyunits.mol, None
    config = {
        "type": Component, "elemental_composition": data["elements"],
        "enth_mol_ig_comp": RPP5, "cp_mol_ig_comp": RPP5,
        "parameter_data": {
            "mw": (data["mw"], pyunits.kg / pyunits.mol),
            "pressure_crit": (data["Pc"], pyunits.Pa),
            "temperature_crit": (data["Tc"], pyunits.K),
            "omega": data["omega"],
            "cp_mol_ig_comp_coeff": {
                f"a{i}": (a, pyunits.K**-i if i else none)
                for i, a in enumerate(data["cp_gas"])},
            "enth_mol_form_vap_comp_ref": (data["hf_gas"], J_mol),
        },
    }
    if data["gas_only"] and phases != "L":
        if len(phases) > 1:
            config["valid_phase_types"] = PhaseType.vaporPhase
        return config
    # In a liquid-only block a gas is there as a trace only (Idaes_case checks this)
    p = config["parameter_data"]
    config["pressure_sat_comp"] = DIPPR101
    p["pressure_sat_comp_coeff"] = {str(i): (c, none) for i, c in enumerate(data["psat"], 1)}
    config["enth_mol_liq_comp"] = LiquidEnthalpy
    p["enth_vap_coeff"] = {
        str(i): (c, J_mol if i == 1 else none)
        for i, c in enumerate(data["hvap"][1:], 1)}
    config["dens_mol_liq_comp"] = DIPPR105
    c1, c2, c3, c4 = data["rho"]
    p["dens_mol_liq_comp_coeff"] = {
        "1": (c1, pyunits.mol / pyunits.m**3), "2": (c2, none), "3": (c3, pyunits.K),
        "4": (c4, none)}
    if len(phases) > 1:
        form = fugacity if method == "IDEAL" else log_fugacity
        config["phase_equilibrium_form"] = {("Vap", "Liq"): form}
    return config


def property_config(components, method="IDEAL", phases="VL"):
    """Configuration for the GenericParameterBlock of IDAES.

    Args:
        components (Dict): {name in the flowsheet: result of component_data}
        method (String): IDEAL (Raoult) or PENG-ROB (all binary parameters zero)
        phases (String): VL, V or L, like the valid phases of an Aspen Plus block
    """
    if method not in METHODS:
        raise ComponentError(f"Property method '{method}' is not available; use one of {METHODS}")
    if phases == "L":
        gases = [n for n, d in components.items() if not {"psat", "hvap", "rho"} <= set(d)]
        if gases:
            raise ComponentError(f"No liquid data for {', '.join(gases)}, so this case cannot have "
                                 "a liquid-only stream or block")
    if method == "IDEAL":
        eos = {"equation_of_state": Ideal}
    else:
        eos = {"equation_of_state": Cubic, "equation_of_state_options": {"type": CubicType.PR}}
    kinds = {"L": ("Liq", LiquidPhase), "V": ("Vap", VaporPhase)}
    config = {
        "components": {n: _component(d, method, phases) for n, d in components.items()},
        "phases": {kinds[p][0]: {"type": kinds[p][1], **eos} for p in ("L", "V") if p in phases},
        "base_units": {"time": pyunits.s, "length": pyunits.m, "mass": pyunits.kg,
                       "amount": pyunits.mol, "temperature": pyunits.K},
        "state_definition": FTPx,
        "state_bounds": {"flow_mol": (0, 50, 1e5, pyunits.mol / pyunits.s),
                         "temperature": (150, 330, 1800, pyunits.K),
                         "pressure": (1e2, 1e5, 3e7, pyunits.Pa)},
        "pressure_ref": (101325, pyunits.Pa),
        "temperature_ref": (298.15, pyunits.K),
    }
    if len(phases) > 1:
        config["phases_in_equilibrium"] = [("Vap", "Liq")]
        config["phase_equilibrium_state"] = {("Vap", "Liq"): SmoothVLE}
        config["bubble_dew_method"] = IdealBubbleDew if method == "IDEAL" else LogBubbleDew
    if method == "PENG-ROB":
        config["parameter_data"] = {
            "PR_kappa": {(a, b): 0.0 for a in components for b in components}}
    return config


"""Build a case file (see Case.py) as an IDAES flowsheet, and read its results.

Every input of a block becomes a variable with the Aspen Plus name, such as fs.T1.MOLE_RR
or fs.H1.TEMP. The given ones are fixed; the others are results. To change what is
specified, fix another one and unfix the first, as with the specifications of RadFrac.

IDAES solves all equations at once, so each block also needs a start point. Aspen Plus makes
one by itself; here build_case does it, block by block in flow order:
  1. solve the block at a specification that is easy to start from,
  2. move to the given specification, in steps if IPOPT cannot go there at once.
"""
import logging
import math

from pyomo.environ import (
    ConcreteModel, Constraint, Param, TransformationFactory, Var, units as pyunits, value,
)
from pyomo.network import Arc
from pyomo.opt import check_optimal_termination

import idaes.logger as idaeslog
from idaes.core import FlowsheetBlock
from idaes.core.solvers import get_solver
from idaes.core.util.model_statistics import degrees_of_freedom
from idaes.models.properties.modular_properties.base.generic_property import (
    GenericParameterBlock,
)
from idaes.models.properties.modular_properties.base.generic_reaction import (
    GenericReactionParameterBlock,
)
from idaes.models.properties.modular_properties.base.utility import ConcentrationForm
from idaes.models.properties.modular_properties.reactions.dh_rxn import constant_dh_rxn
from idaes.models.properties.modular_properties.reactions.rate_constant import arrhenius
from idaes.models.properties.modular_properties.reactions.rate_forms import power_law_rate
from idaes.models.unit_models import (
    CSTR, PFR, Feed, Flash, Heater, HeatExchanger, Mixer, PressureChanger, Separator,
    StoichiometricReactor,
)
from idaes.models.unit_models.heat_exchanger import (
    HeatExchangerFlowPattern, delta_temperature_lmtd_callback,
)
from idaes.models.unit_models.mixer import MomentumMixingType
from idaes.models.unit_models.pressure_changer import ThermodynamicAssumption
from idaes.models_extra.column_models import TrayColumn
from idaes.models_extra.column_models.condenser import CondenserType, TemperatureSpec

from . import Case
from .Column_start import StageColumn
from .Idaes_properties import component_data, property_config

log = logging.getLogger(__name__)
T0 = 273.15
KMOL_HR, KW, BAR, K = pyunits.kmol / pyunits.hr, pyunits.kW, pyunits.bar, pyunits.K
QUIET = idaeslog.CRITICAL
# K. IDAES rounds off the bubble and dew point by 0.01 and 0.0005 K. For a nearly pure product
# that is a visible part of the boiling range, and shows up as lost material and heat. The
# blocks are started with the first values and solved again with the smaller ones.
ROUNDING = {"eps_1_Vap_Liq": (1e-4, 1e-5, 1e-6), "eps_2_Vap_Liq": (1e-6, 1e-7, 1e-8)}
PURE = 0.9995   # a larger mole fraction counts as a pure component


class BuildError(Exception):
    """A block could not be solved. The message names the block and what to look at."""


def text(name):
    """Aspen Plus input name as a Python name: MOLE-RR -> MOLE_RR, D:F -> D_F."""
    return name.replace("-", "_").replace(":", "_")


# -- solving a block at a time ---------------------------------------------------
# IPOPT normally moves the start point away from bounds, which spoils a good one
STAY_CLOSE = {"max_iter": 100, "bound_push": 1e-8, "mu_init": 1e-6}
USUAL = {"max_iter": 200}


def _solve(block):
    """Solve from the present values, first close to them and then with the usual options."""
    start = _state(block)
    for options in (STAY_CLOSE, USUAL):
        try:
            result = get_solver("ipopt", solver_options=options).solve(block)
            if check_optimal_termination(result):
                return True
        except (ValueError, RuntimeError, ArithmeticError) as err:
            log.debug("%s: %s", block.name, err)
        _restore(start)
    return False


def _state(block):
    return [(v, v.value, v.fixed) for v in block.component_data_objects(Var)]


def _restore(state):
    for v, number, fixed in state:
        v.set_value(number, skip_validation=True)
        v.fixed = fixed


def _move(block, release, targets, steps=(1, 4, 16)):
    """From a solved block, release some fixed variables and bring others to their targets."""
    for v in release:
        v.unfix()
    starts = [value(v) for v, _ in targets]
    state = _state(block)
    for count in steps:
        _restore(state)
        for i in range(1, count + 1):
            for (v, target), start in zip(targets, starts):
                v.fix(start + (target - start) * i / count)
            if not _solve(block):
                break
        else:
            return
    _restore(state)
    goal = ", ".join(f"{v.local_name} = {t:.6g} (reached so far {s:.6g})"
                     for (v, t), s in zip(targets, starts))
    raise BuildError(f"block {block.local_name}: no solution found for {goal}. Check that it is "
                     "physically possible, or begin from an easier value")


# -- inputs with Aspen Plus names --------------------------------------------------
def _named(unit, name, expression, units=None):
    """Variable equal to an expression, in the units of the case file. It adds no freedom."""
    if units is not None:
        expression = pyunits.convert(expression, units)
    try:
        start = value(expression)
    except (ValueError, ZeroDivisionError):
        start = 1.0
    unit.add_component(text(name), Var(initialize=start, units=units))
    var = getattr(unit, text(name))
    unit.add_component(f"eq_{text(name)}", Constraint(expr=var == expression))
    return var


def _named_by_component(unit, name, expressions):
    unit.add_component(text(name), Var(list(expressions), initialize=0.5))
    var = getattr(unit, text(name))
    unit.add_component(f"eq_{text(name)}", Constraint(
        list(expressions), rule=lambda b, j: var[j] == expressions[j]))
    return var


def _refresh(unit):
    """Start values of the named variables from the present state."""
    for c in unit.component_objects(Constraint, descend_into=False):
        if c.local_name.startswith("eq_") and hasattr(unit, c.local_name[3:]):
            for data in c.values():
                left, right = data.body.args if data.body.nargs() == 2 else (None, None)
                if left is not None and getattr(left, "is_variable_type", lambda: False)():
                    if not left.fixed:
                        left.set_value(left.value - value(data.body), skip_validation=True)


def _vapour_fraction(state):
    phases = list(state.params.phase_list)
    if phases == ["Vap"]:
        return 1.0
    return state.phase_frac["Vap"] if "Vap" in phases else 0.0


def _thermal(unit, inlet, outlet, heat):
    """TEMP, PRES, DP, DUTY and VFRAC of a block with one inlet and one outlet."""
    _named(unit, "TEMP", outlet.temperature, K)
    _named(unit, "PRES", outlet.pressure, BAR)
    _named(unit, "DP", inlet.pressure - outlet.pressure, BAR)
    if heat is not None:
        _named(unit, "DUTY", heat, KW)
    if len(outlet.params.phase_list) > 1:
        _named(unit, "VFRAC", _vapour_fraction(outlet))


def _pressure_target(unit, b):
    return (unit.DP, b["DP"]) if b.get("PRES") is None else (unit.PRES, b["PRES"])


def _thermal_targets(unit, b):
    key = next(k for k in ("TEMP", "DUTY", "VFRAC") if k in b)
    return [(getattr(unit, key), b[key] + T0 if key == "TEMP" else b[key]),
            _pressure_target(unit, b)]


# -- the flowsheet -------------------------------------------------------------------
class Builder:
    def __init__(self, case):
        self.case = case
        self.data = {c: component_data(c) for c in case["COMPONENTS"]}
        self._check_balances()
        self.m = ConcreteModel(name=case["TITLE"] or "case")
        self.fs = self.m.fs = FlowsheetBlock(dynamic=False)
        self.sources, self.targets = {}, {}
        self.solvers = {}   # block: what to solve again in a recycle

    def _check_balances(self):
        for name, r in self.case["REACTIONS"].items():
            for element in {e for c in r["STOIC"] for e in self.data[c]["elements"]}:
                total = sum(n * self.data[c]["elements"].get(element, 0)
                            for c, n in r["STOIC"].items())
                if abs(total) > 1e-6:
                    raise Case.CaseError(f"reaction {name}: element {element} is not balanced")

    def props(self, phases="VL"):
        name = "props_" + phases
        if self.fs.component(name) is None:
            self.fs.add_component(name, GenericParameterBlock(
                **property_config(self.data, self.case["PROPERTIES"], phases)))
        return self.fs.component(name)

    def reactions(self, names, phase):
        """Reaction package. Aspen Plus gives rates in kmol/m3/s for molarities in kmol/m3."""
        label, p = "rxn_" + "_".join(names) + "_" + phase, {"V": "Vap", "L": "Liq"}[phase]
        label = label.replace("-", "_")
        if self.fs.component(label) is not None:
            return self.fs.component(label)
        configs = {}
        for name in names:
            r = self.case["REACTIONS"][name]
            order = {(p, c): n for c, n in r["EXP"].items() if n}
            total = sum(order.values())
            k_units = pyunits.mol / pyunits.m**3 / pyunits.s / (pyunits.mol / pyunits.m**3)**total
            configs[name] = {
                "stoichiometry": {(p, c): n for c, n in r["STOIC"].items()},
                "heat_of_reaction": constant_dh_rxn, "rate_constant": arrhenius,
                "rate_form": power_law_rate, "concentration_form": ConcentrationForm.molarity,
                "parameter_data": {
                    "reaction_order": order,
                    # Not used: the enthalpies of the streams contain the formation enthalpy
                    "dh_rxn_ref": (0, pyunits.J / pyunits.mol),
                    "arrhenius_const": (r["PRE-EXP"] * 1000 ** (1 - total), k_units),
                    "energy_activation": (r["ACT-ENERGY"] * 1000, pyunits.J / pyunits.mol),
                },
            }
        self.fs.add_component(label, GenericReactionParameterBlock(
            property_package=self.props(phase), rate_reactions=configs,
            base_units={"time": pyunits.s, "length": pyunits.m, "mass": pyunits.kg,
                        "amount": pyunits.mol, "temperature": pyunits.K}))
        return self.fs.component(label)

    # -- streams -----------------------------------------------------------------
    def feed(self, name, s):
        phases = "VL"
        if "TEMP" in s:
            z = {c: s["MOLE-FRAC"].get(c, 0) for c in self.data}
            phases = self._phase(z, s["TEMP"] + T0, s["PRES"] * 1e5)
        elif max(s["MOLE-FRAC"].values()) > PURE:
            raise Case.CaseError(f"stream {name}: VFRAC does not work for a pure component; give "
                                 "TEMP a little above or below its boiling point")
        unit = self.add(name, Feed(property_package=self.props(phases)))
        state = unit.properties[0]
        for c in self.data:
            state.mole_frac_comp[c].fix(max(s["MOLE-FRAC"].get(c, 0), 1e-8))
        state.flow_mol.fix(s["MOLE-FLOW"] / 3.6)
        state.pressure.fix(s["PRES"] * 1e5)
        state.temperature.fix(s["TEMP"] + T0 if "TEMP" in s else 350)
        if "VFRAC" in s:
            state.phase_frac  # build it before the start point is made
            state.temperature_bubble, state.temperature_dew
        unit.initialize(outlvl=QUIET)
        for key, var, units in (("MOLE-FLOW", state.flow_mol, KMOL_HR), ("PRES", state.pressure, BAR),
                                ("TEMP", state.temperature, K)):
            _named(unit, key, var, units)
            var.unfix()
            getattr(unit, key.replace("-", "_")).fix()
        if "VFRAC" in s:
            if any(d["gas_only"] for d in self.data.values()):
                raise Case.CaseError(f"stream {name}: VFRAC does not work with gases that "
                                     "never condense; give TEMP")
            _named(unit, "VFRAC", _vapour_fraction(state))
            self._start_between_bubble_and_dew(unit, state, s["VFRAC"])
            if s["VFRAC"] in (0, 1):
                self._saturate(unit, state, s["VFRAC"])
                _move(unit, [unit.TEMP], [(unit.PRES, s["PRES"])])
            else:
                _move(unit, [unit.TEMP], [(unit.VFRAC, s["VFRAC"])])
        self.sources[name] = unit.outlet
        self.solvers[name] = unit

    @staticmethod
    def _start_between_bubble_and_dew(unit, state, fraction):
        pair = next(iter(state.temperature_bubble))
        bubble, dew = value(state.temperature_bubble[pair]), value(state.temperature_dew[pair])
        unit.TEMP.fix(bubble + (0.05 + 0.9 * fraction) * (dew - bubble))
        _solve(unit)

    @staticmethod
    def _saturate(unit, state, fraction):
        """VFRAC 0 or 1 holds for every temperature outside the two-phase range, so the
        bubble or dew point is the specification instead."""
        pair = next(iter(state.temperature_bubble))
        point = (state.temperature_dew if fraction else state.temperature_bubble)[pair]
        unit.TEMP.set_value(value(point))
        state.temperature.set_value(value(point))
        unit.saturated = Constraint(expr=state.temperature == point)

    def inlet(self, port, stream):
        """Give an inlet the values of its stream and hold it there."""
        self.targets[stream] = port
        source = self.sources[stream]
        for key, var in port.vars.items():
            for i in var:
                guess = source[key][i] if isinstance(source, dict) else value(source.vars[key][i])
                var[i].fix(guess)

    @staticmethod
    def free(ports):
        for port in ports:
            port.unfix()

    def _phase(self, z, T, P):
        """V or L if a stream is clearly one phase (by Raoult's law), otherwise VL."""
        z = {c: x for c, x in z.items() if x > 1e-6}
        condensing = {c: x for c, x in z.items() if not self.data[c]["gas_only"]}
        if sum(x * P / self._psat(c, T - 2) for c, x in condensing.items()) < 1:
            return "V"
        if len(condensing) == len(z) and sum(
                x * self._psat(c, T + 2) for c, x in z.items()) < P:
            return "L"
        return "VL"

    def _phases(self, name, b, key, streams):
        """Phases to calculate in a block, given or found from its inlets.

        For a nearly pure stream bubble and dew point coincide, and temperature and pressure
        do not tell how much has boiled. IDAES then finds no solution with VL, so the phase
        of the inlet is used and checked afterwards by _still_one_phase.
        """
        given = b.get(key, "VL")
        inlets = [self._values(s) for s in streams]
        gas = max(sum(z[c] for c in z if self.data[c]["gas_only"]) for z, _, _, _ in inlets)
        if given == "L" and gas > 1e-3:
            raise Case.CaseError(f"block {name}: a liquid-only block gets {gas:.1%} of gases that "
                                 "never condense; take them out in a FLASH2 first")
        if given != "VL":
            return given
        total = sum(F for _, F, _, _ in inlets)
        mixed = {c: sum(z[c] * F for z, F, _, _ in inlets) / total for c in self.data}
        found = {self._phase(z, T, P) for z, _, T, P in inlets}
        if max(mixed.values()) > PURE:
            if len(found) > 1 or "VL" in found:
                raise Case.CaseError(f"block {name}: its feed is a nearly pure component at its "
                                     "boiling point or in two phases, which the templates cannot "
                                     "describe. Change TEMP or PRES of the feed")
            return found.pop()
        return "VL"

    def _still_one_phase(self, name, b, key, state):
        if b.get(key, "VL") != "VL" or len(state.params.phase_list) > 1:
            return
        phase = "V" if "Vap" in state.params.phase_list else "L"
        z = {c: value(x) for c, x in state.mole_frac_comp.items()}
        if self._phase(z, value(state.temperature), value(state.pressure)) not in (phase, "VL"):
            raise Case.CaseError(f"block {name}: a nearly pure stream boils or condenses here, "
                                 "which the templates cannot describe")

    def _values(self, stream):
        """Composition, mol/s, K and Pa of a stream."""
        source = self.sources[stream]
        get = (lambda k, i: source[k][i]) if isinstance(source, dict) else (
            lambda k, i: value(source.vars[k][i]))
        return ({c: get("mole_frac_comp", (0, c)) for c in self.data}, get("flow_mol", 0),
                get("temperature", 0), get("pressure", 0))

    def add(self, name, unit):
        self.fs.add_component(name, unit)
        unit = self.fs.component(name)
        self._round(unit, 0)
        return unit

    @staticmethod
    def _round(unit, step):
        found = [p for p in unit.component_objects(Param, descend_into=True)
                 if p.local_name in ROUNDING]
        for p in found:
            p.set_value(ROUNDING[p.local_name][step])
        return bool(found)

    def _sharpen(self, unit):
        """Reduce the rounding as far as the solver follows."""
        for step in (1, 2):
            if not self._round(unit, step):
                return
            if not _solve(unit):
                log.warning("block %s: the phase boundaries stay rounded by %g K",
                            unit.local_name, ROUNDING["eps_1_Vap_Liq"][step - 1])
                self._round(unit, step - 1)
                return

    # -- blocks ------------------------------------------------------------------
    def build(self):
        for name, s in self.case["STREAMS"].items():
            if name in Case.tears(self.case):
                if "VFRAC" in s:
                    raise Case.CaseError(f"stream {name}: a first guess needs TEMP, not VFRAC")
                self.sources[name] = {
                    "flow_mol": {0: s["MOLE-FLOW"] / 3.6}, "temperature": {0: s["TEMP"] + T0},
                    "pressure": {0: s["PRES"] * 1e5},
                    "mole_frac_comp": {(0, c): max(s["MOLE-FRAC"].get(c, 0), 1e-8)
                                       for c in self.data}}
            else:
                self.feed(name, s)
        blocks = Case.order(self.case)
        for name in blocks:
            b = self.case["BLOCKS"][name]
            try:
                ins, outs = getattr(self, b["TYPE"].lower())(name, b)
            except (BuildError, Case.CaseError):
                raise
            except Exception as err:   # IDAES raises many kinds when a start point fails
                raise BuildError(f"block {name}: IDAES could not start it "
                                 f"({type(err).__name__}: {err})") from err
            self.solvers[name] = self.fs.component(name)
            self._sharpen(self.fs.component(name))
            self.free(ins)
            self.sources.update(outs)
        self.connect(blocks)
        self.m.case, self.m.stream_ports = self.case, self.sources
        return self.m

    def connect(self, blocks):
        for stream, port in self.targets.items():
            self.fs.add_component(f"s_{stream}", Arc(source=self.sources[stream],
                                                     destination=port))
        TransformationFactory("network.expand_arcs").apply_to(self.m)
        if not Case.tears(self.case):
            return
        # Recycles: go around a few times, as a sequential simulator does, then all at once
        for turn in range(1, 41):
            for name in blocks:
                unit = self.solvers[name]
                ins = [(s, self.targets[s]) for _, s in Case.ports(self.case["BLOCKS"][name])[0]]
                for stream, port in ins:
                    self.inlet(port, stream)
                good = _solve(unit)
                self.free(port for _, port in ins)
                if not good:
                    raise BuildError(f"block {name}: no solution in round {turn} of the recycle. "
                                     "Give a better first guess for the recycle stream")
            if turn % 5 == 0 and degrees_of_freedom(self.m) == 0 and _solve(self.m):
                return
        raise BuildError("the recycle did not close. Check that something can leave the loop "
                         "(a purge), or give a better first guess")

    def flash2(self, name, b):
        unit = self.add(name, Flash(property_package=self.props()))
        ins, _ = self._single(unit, unit.inlet, b)
        return ins, {b["OUT"]["V"]: unit.vap_outlet, b["OUT"]["L"]: unit.liq_outlet}

    def heater(self, name, b):
        phases = self._phases(name, b, "PHASE", [b["IN"]])
        unit = self.add(name, Heater(property_package=self.props(phases),
                                     has_pressure_change=True))
        ins, out = self._single(unit, unit.inlet, b)
        self._still_one_phase(name, b, "PHASE", out)
        return ins, {b["OUT"]: unit.outlet}

    def _single(self, unit, inlet, b, extra=()):
        """Start and specify a block with one inlet, one outlet, heat and pressure change."""
        self.inlet(inlet, b["IN"])
        cv = unit.control_volume
        entry, out = cv.properties_in[0], cv.properties_out[0]
        two_phase = len(out.params.phase_list) > 1
        if two_phase and not any(d["gas_only"] for d in self.data.values()):
            out.temperature_bubble, out.temperature_dew
        elif "VFRAC" in b:
            raise Case.CaseError(f"block {unit.local_name}: VFRAC needs components that condense, "
                                 "and PHASE VL; give TEMP or DUTY")
        T = b["TEMP"] + T0 if "TEMP" in b else value(entry.temperature)
        out.temperature.fix(T)
        unit.deltaP.fix(0)
        unit.initialize(outlvl=QUIET)
        _thermal(unit, entry, out, unit.heat_duty[0])
        _refresh(unit)
        out.temperature.unfix()
        unit.deltaP.unfix()
        unit.TEMP.fix(T)
        unit.DP.fix(0)
        if not _solve(unit):
            raise BuildError(f"block {unit.local_name}: no solution at {T - T0:.1f} degC, where "
                             "the start point is made. Check its feed")
        targets = _thermal_targets(unit, b) + list(extra)
        fixed = [unit.TEMP, unit.DP]
        if "VFRAC" in b:
            self._start_between_bubble_and_dew(unit, out, b["VFRAC"])
            if b["VFRAC"] in (0, 1):
                self._saturate(unit, out, b["VFRAC"])
                targets = targets[1:]
        _move(unit, fixed, targets)
        return [inlet], out

    def mixer(self, name, b):
        phases = self._phases(name, b, "PHASE", b["IN"])
        unit = self.add(name, Mixer(property_package=self.props(phases), inlet_list=b["IN"],
                                    momentum_mixing_type=MomentumMixingType.none))
        ins = [getattr(unit, s) for s in b["IN"]]
        for port, stream in zip(ins, b["IN"]):
            self.inlet(port, stream)
        out = unit.mixed_state[0]
        outside = [s for s in b["IN"] if s not in self._downstream(name)]
        if not outside and not b["PRES"]:
            raise Case.CaseError(f"block {name}: every inlet depends on this mixer, so its "
                                 "pressure is not defined; give PRES")
        lowest = min((getattr(unit, s + "_state")[0] for s in outside or b["IN"]),
                     key=lambda state: value(state.pressure))
        P = b["PRES"] * 1e5 if b["PRES"] else value(lowest.pressure)
        out.pressure.fix(P)
        unit.initialize(outlvl=QUIET)
        out.pressure.unfix()
        _named(unit, "PRES", out.pressure, BAR)
        if b["PRES"]:
            unit.PRES.fix(b["PRES"])
        else:   # As in Aspen Plus the lowest inlet pressure, but not that of a recycle
            unit.lowest_pressure = Constraint(expr=out.pressure == lowest.pressure)
        if not _solve(unit):
            raise BuildError(f"block {name}: the mixer has no solution")
        return ins, {b["OUT"]: unit.outlet}

    def _downstream(self, name):
        """All streams that depend on a block."""
        found, waiting = set(), [name]
        while waiting:
            for _, stream in Case.ports(self.case["BLOCKS"][waiting.pop()])[1]:
                if stream not in found:
                    found.add(stream)
                    waiting += [n for n, b in self.case["BLOCKS"].items()
                                if stream in [s for _, s in Case.ports(b)[0]]]
        return found

    def fsplit(self, name, b):
        z, _, T, P = self._values(b["IN"])
        unit = self.add(name, Separator(property_package=self.props(self._phase(z, T, P)),
                                        outlet_list=b["OUT"]))
        self.inlet(unit.inlet, b["IN"])
        for stream, fraction in b["FRAC"].items():
            unit.split_fraction[0, stream].fix(fraction)
        unit.initialize(outlvl=QUIET)
        return [unit.inlet], {s: getattr(unit, s) for s in b["OUT"]}

    def pump(self, name, b):
        self._phases(name, {"PHASE": "L"}, "PHASE", [b["IN"]])
        unit = self.add(name, PressureChanger(
            property_package=self.props("L"), thermodynamic_assumption=ThermodynamicAssumption.pump))
        self.inlet(unit.inlet, b["IN"])
        unit.outlet.pressure.fix(b["PRES"] * 1e5)
        unit.efficiency_pump.fix(b["EFF"])
        unit.initialize(outlvl=QUIET)
        _named(unit, "PRES", unit.control_volume.properties_out[0].pressure, BAR)
        _named(unit, "WNET", unit.work_mechanical[0], KW)
        unit.outlet.pressure.unfix()
        unit.PRES.fix(b["PRES"])
        if not _solve(unit):
            raise BuildError(f"block {name}: the pump has no solution")
        return [unit.inlet], {b["OUT"]: unit.outlet}

    def heatx(self, name, b):
        hot_phases = self._phases(name, b, "PHASE-HOT", [b["IN"]["HOT"]])
        cold_phases = self._phases(name, b, "PHASE-COLD", [b["IN"]["COLD"]])
        unit = self.add(name, HeatExchanger(
            hot_side={"property_package": self.props(hot_phases), "has_pressure_change": True},
            cold_side={"property_package": self.props(cold_phases), "has_pressure_change": True},
            delta_temperature_callback=delta_temperature_lmtd_callback,
            flow_pattern=HeatExchangerFlowPattern.crossflow))   # counter-current with factor FT
        self.inlet(unit.hot_side_inlet, b["IN"]["HOT"])
        self.inlet(unit.cold_side_inlet, b["IN"]["COLD"])
        hot, cold = (value(p.temperature[0]) for p in (unit.hot_side_inlet, unit.cold_side_inlet))
        if hot <= cold:
            raise Case.CaseError(f"block {name}: the HOT stream ({hot - T0:.1f} degC) is not hotter "
                                 f"than the COLD one ({cold - T0:.1f} degC)")
        for key, T in (("T-HOT", b.get("T-HOT")), ("T-COLD", b.get("T-COLD"))):
            if T is not None and not cold < T + T0 < hot:
                raise Case.CaseError(f"block {name}: {key} must lie between the two inlet "
                                     f"temperatures, {cold - T0:.1f} and {hot - T0:.1f} degC")
        flow = min(value(p.flow_mol[0]) for p in (unit.hot_side_inlet, unit.cold_side_inlet))
        U = b["U"] * 1000
        area = 0.3 * flow * 100 / (U * b["FT"])   # about 0.3 transfer units at 100 J/mol/K
        unit.overall_heat_transfer_coefficient.fix(U)
        unit.crossflow_factor.fix(b["FT"])
        unit.area.fix(area)
        unit.hot_side.deltaP.fix(-b["DP-HOT"] * 1e5)
        unit.cold_side.deltaP.fix(-b["DP-COLD"] * 1e5)
        unit.initialize(outlvl=QUIET)
        _named(unit, "AREA", unit.area, pyunits.m**2)
        _named(unit, "DUTY", unit.heat_duty[0], KW)
        _named(unit, "T-HOT", unit.hot_side.properties_out[0].temperature, K)
        _named(unit, "T-COLD", unit.cold_side.properties_out[0].temperature, K)
        unit.area.unfix()
        unit.AREA.fix(area)
        if not _solve(unit):
            raise BuildError(f"block {name}: the exchanger has no start point")
        key = next(k for k in ("AREA", "DUTY", "T-HOT", "T-COLD") if k in b)
        target = b[key] + T0 if key.startswith("T-") else b[key]
        _move(unit, [unit.AREA], [(getattr(unit, text(key)), target)])
        self._still_one_phase(name, b, "PHASE-HOT", unit.hot_side.properties_out[0])
        self._still_one_phase(name, b, "PHASE-COLD", unit.cold_side.properties_out[0])
        return ([unit.hot_side_inlet, unit.cold_side_inlet],
                {b["OUT"]["HOT"]: unit.hot_side_outlet, b["OUT"]["COLD"]: unit.cold_side_outlet})

    # -- reactors ------------------------------------------------------------------
    def rstoic(self, name, b):
        self._phases(name, b, "PHASE", [b["IN"]])
        p = {"V": "Vap", "L": "Liq"}[b["PHASE"]]
        label = f"stoic_{name}"
        self.fs.add_component(label, GenericReactionParameterBlock(
            property_package=self.props(b["PHASE"]),
            rate_reactions={r: {
                "stoichiometry": {(p, c): n
                                  for c, n in self.case["REACTIONS"][r]["STOIC"].items()},
                "heat_of_reaction": constant_dh_rxn,
                "parameter_data": {"dh_rxn_ref": (0, pyunits.J / pyunits.mol)},
            } for r in b["REACTIONS"]},
            base_units={"time": pyunits.s, "length": pyunits.m, "mass": pyunits.kg,
                        "amount": pyunits.mol, "temperature": pyunits.K}))
        unit = self.add(name, StoichiometricReactor(
            property_package=self.props(b["PHASE"]), reaction_package=self.fs.component(label),
            has_heat_of_reaction=False, has_heat_transfer=True, has_pressure_change=True))
        self.inlet(unit.inlet, b["IN"])
        inlet = unit.inlet
        unit.CONV = Var(list(b["REACTIONS"]), initialize={r: x["CONV"]
                                                          for r, x in b["REACTIONS"].items()})
        unit.CONV.fix()

        def conversion(u, r):
            key = b["REACTIONS"][r]["KEY"]
            nu = -self.case["REACTIONS"][r]["STOIC"][key]
            return (u.rate_reaction_extent[0, r] * nu
                    == u.CONV[r] * inlet.flow_mol[0] * inlet.mole_frac_comp[0, key])

        unit.eq_conversion = Constraint(list(b["REACTIONS"]), rule=conversion)
        used = {}
        for r, x in b["REACTIONS"].items():
            ratio = x["CONV"] * value(inlet.mole_frac_comp[0, x["KEY"]]) / -self.case[
                "REACTIONS"][r]["STOIC"][x["KEY"]]
            for c, n in self.case["REACTIONS"][r]["STOIC"].items():
                used[c] = used.get(c, 0) + n * ratio
        for c, n in used.items():
            if value(inlet.mole_frac_comp[0, c]) + n < -1e-9:
                raise Case.CaseError(f"block {name}: these conversions use more {c} than enters")
        ins, _ = self._single(unit, inlet, b)
        return ins, {b["OUT"]: unit.outlet}

    def rcstr(self, name, b):
        self._phases(name, b, "PHASE", [b["IN"]])
        unit = self.add(name, CSTR(
            property_package=self.props(b["PHASE"]),
            reaction_package=self.reactions(b["REACTIONS"], b["PHASE"]),
            has_heat_of_reaction=False, has_heat_transfer=True, has_pressure_change=True))
        _named(unit, "VOL", unit.volume[0], pyunits.m**3)
        flow = self._volume_flow(b)
        small = min(b["VOL"], flow)   # at most one second of residence time to start with
        unit.VOL.fix(small)
        ins, _ = self._single(unit, unit.inlet, b, extra=[(unit.VOL, b["VOL"])])
        return ins, {b["OUT"]: unit.outlet}

    def _volume_flow(self, b):
        """Rough inlet flow in m3/s."""
        _, flow, T, P = self._values(b["IN"])
        return flow * (1e-4 if b["PHASE"] == "L" else 8.314 * T / P)

    def rplug(self, name, b):
        self._phases(name, b, "PHASE", [b["IN"]])
        unit = self.add(name, PFR(
            property_package=self.props(b["PHASE"]),
            reaction_package=self.reactions(b["REACTIONS"], b["PHASE"]),
            has_heat_of_reaction=False, has_heat_transfer="TEMP" in b, has_pressure_change=False,
            transformation_method="dae.collocation", transformation_scheme="LAGRANGE-RADAU",
            finite_elements=10, collocation_points=3))
        self.inlet(unit.inlet, b["IN"])
        cv = unit.control_volume
        first = cv.length_domain.first()
        entry, out = cv.properties[0, first], cv.properties[0, cv.length_domain.last()]
        _named(unit, "LENGTH", unit.length, pyunits.m)
        unit.DIAM = Var(initialize=b["DIAM"], units=pyunits.m)
        unit.DIAM.fix()
        unit.eq_diameter = Constraint(expr=unit.area == math.pi / 4 * unit.DIAM**2)
        unit.area.set_value(math.pi / 4 * b["DIAM"]**2)
        if "TEMP" in b:
            unit.TEMP = Var(initialize=b["TEMP"] + T0, units=K)
            unit.TEMP.fix()
            unit.eq_isothermal = Constraint(
                [x for x in cv.length_domain if x != first],
                rule=lambda u, x: cv.properties[0, x].temperature == u.TEMP)
            if abs(value(entry.temperature) - b["TEMP"] - T0) > 0.01:
                log.warning("block %s: the feed enters at %.1f degC but reacts at TEMP; its "
                            "heating is part of DUTY", name, value(entry.temperature) - T0)
        volume = math.pi / 4 * b["DIAM"]**2 * b["LENGTH"]
        small = b["LENGTH"] * min(1, 0.1 * self._volume_flow(b) / volume)
        unit.LENGTH.fix(small)
        unit.length.set_value(small)
        for x in cv.length_domain:   # start from the feed everywhere
            state = cv.properties[0, x]
            state.flow_mol.set_value(value(entry.flow_mol))
            state.pressure.set_value(value(entry.pressure))
            state.temperature.set_value(b["TEMP"] + T0 if "TEMP" in b and x != first
                                        else value(entry.temperature))
            for c in self.data:
                state.mole_frac_comp[c].set_value(value(entry.mole_frac_comp[c]))
        phase = {"V": "Vap", "L": "Liq"}[b["PHASE"]]
        _named(unit, "DUTY", out.get_enthalpy_flow_terms(phase)
               - entry.get_enthalpy_flow_terms(phase), KW)
        unit.initialize(outlvl=QUIET)
        if not _solve(unit):
            raise BuildError(f"block {name}: the reactor has no start point")
        _move(unit, [], [(unit.LENGTH, b["LENGTH"])], steps=(1, 5, 20))
        return [unit.inlet], {b["OUT"]: unit.outlet}

    # -- column --------------------------------------------------------------------
    def radfrac(self, name, b):
        if any(d["gas_only"] for d in self.data.values()):
            raise Case.CaseError(f"block {name}: a column cannot contain gases that never "
                                 "condense; remove them in a FLASH2 and use other COMPONENTS")
        total = b["CONDENSER"] == "TOTAL"
        trays, feed_tray = b["NSTAGE"] - 2, b["FEED-STAGE"] - 1
        unit = self.add(name, TrayColumn(
            property_package=self.props(), number_of_trays=trays, feed_tray_location=feed_tray,
            condenser_type=CondenserType.totalCondenser if total
            else CondenserType.partialCondenser,
            condenser_temperature_spec=TemperatureSpec.atBubblePoint if total
            else TemperatureSpec.customTemperature,
            has_heat_transfer=False, has_pressure_change=True))
        self.inlet(unit.feed, b["IN"])
        feed = unit.feed
        F = value(feed.flow_mol[0]) * 3.6
        x = {c: value(feed.mole_frac_comp[0, c]) for c in self.data}
        profile = self._column_profile(unit, b, F, x, total)
        D, RR = float(profile["MOLE-D"]), float(profile["MOLE-RR"])
        condenser, reboiler = unit.condenser, unit.reboiler
        if not total:
            condenser.reflux_ratio.fix(1e6)   # all liquid goes back, the product is vapour
        trays = [unit.rectification_section[i] for i in range(1, feed_tray)] + [unit.feed_tray]
        trays += [unit.stripping_section[i] for i in range(feed_tray + 1, b["NSTAGE"] - 1)]
        self._column_names(unit, b, trays, total)
        self._start_column(unit, trays, profile, total)
        _refresh(unit)
        targets = []
        for key in Case.COLUMN_SPECS:
            if key in b:
                var = getattr(unit, text(key))
                if isinstance(b[key], dict):
                    (component, number), = b[key].items()
                    var = var[component]
                else:
                    number = b[key]
                targets.append((var, number))
        # MOLE-RR and MOLE-D converge most easily. At very high purity the products change
        # abruptly with MOLE-D, and the given specifications are the better start.
        easy = [(unit.MOLE_RR, RR), (unit.MOLE_D, D)]
        for first in (easy, targets):
            for var, number in first:
                var.fix(number)
            if _solve(unit):
                break
            for var, _ in first:
                var.unfix()
        else:
            raise BuildError(f"block {name}: no start point for the column at MOLE-RR {RR:.2f} and "
                             f"MOLE-D {D:.2f}. Check the feed, PRES1 and DP-STAGE")
        if first is easy:
            _move(unit, [var for var, _ in easy], targets)
        return [unit.feed], {
            b["OUT"]["D"]: condenser.distillate if total else condenser.vapor_outlet,
            b["OUT"]["B"]: reboiler.bottoms}

    @staticmethod
    def _split(state, fraction):
        """Solve a two-phase state at a vapour fraction. A small error of the temperature, or
        another property method, would change the flows of the phases a lot."""
        pair = next(iter(state.temperature_bubble))
        bubble, dew = value(state.temperature_bubble[pair]), value(state.temperature_dew[pair])
        held = [state.flow_mol, state.pressure, state.phase_frac["Vap"]]
        held += list(state.mole_frac_comp.values())
        state.temperature.set_value(bubble + fraction * (dew - bubble))
        state.phase_frac["Vap"].set_value(fraction)
        for v in held:
            v.fix()
        total = state.component("sum_mole_frac_out")   # not needed while all are fixed
        if total is not None:
            total.deactivate()
        limits = state.temperature.lb, state.temperature.ub
        # A cubic equation of state has other roots far away from the two-phase range
        state.temperature.setlb(min(bubble, dew) - 1)
        state.temperature.setub(max(bubble, dew) + 1)
        _solve(state)
        state.temperature.setlb(limits[0])
        state.temperature.setub(limits[1])
        if total is not None:
            total.activate()
        for v in held:
            v.unfix()

    def _psat(self, c, T):
        c1, c2, c3, c4, c5 = self.data[c]["psat"]
        return math.exp(c1 + c2 / T + c3 * math.log(T) + c4 * T**c5)

    def _bubble(self, x, P):
        low, high = 150.0, 900.0
        for _ in range(60):
            T = (low + high) / 2
            low, high = (T, high) if sum(
                x[c] * self._psat(c, T) for c in x) < P else (low, T)
        return T

    def _column_guess(self, b, F, z):
        """Distillate (kmol/hr) and reflux ratio to start from."""
        P = b["PRES1"] * 1e5
        by_volatility = sorted(z, key=lambda c: -self._psat(c, self._bubble(z, P)))
        D = b.get("MOLE-D", F - b["MOLE-B"] if "MOLE-B" in b else b.get("D:F", 0) * F)
        if D >= F or D < 0:
            raise Case.CaseError(f"the column gets only {F:.2f} kmol/hr of feed, not more than "
                                 "MOLE-D or MOLE-B")
        if not D:
            if "RECOV-D" in b or "MOLE-FRAC-D" in b:
                key = next(iter(b.get("RECOV-D") or b["MOLE-FRAC-D"]))
                last = by_volatility.index(key) + 1
            elif "MOLE-FRAC-B" in b:
                (key, fraction), = b["MOLE-FRAC-B"].items()
                last = by_volatility.index(key) + (fraction < 0.5)
            else:
                last = 1
            D = min(max(F * sum(z[c] for c in by_volatility[:last]), 0.05 * F), 0.95 * F)
        return D, min(max(b.get("MOLE-RR", 2.0), 0.3), 20)

    def _column_profile(self, unit, b, F, z, total):
        """Start point from Column_start, already at the given specifications if they exist."""
        D, RR = self._column_guess(b, F, z)
        names = list(self.data)
        feed = unit.feed_tray.properties_in_feed
        feed.initialize(outlvl=QUIET, hold_state=False)
        h_feed = value(sum(feed[0].get_enthalpy_flow_terms(p) for p in ("Liq", "Vap"))
                       / feed[0].flow_mol)
        pressures = [(b["PRES1"] + b["DP-STAGE"] * i) * 1e5 for i in range(b["NSTAGE"])]
        column = StageColumn(list(self.data.values()), F, [z[c] for c in names], h_feed,
                             pressures, b["FEED-STAGE"], total)
        targets = []
        for key in Case.COLUMN_SPECS:
            if key in b and isinstance(b[key], dict):
                (component, number), = b[key].items()
                targets.append((key, names.index(component), number))
            elif key in b:
                targets.append((key, None, b[key]))
        profile = column.meet(targets, D, RR)
        profile["P"] = pressures
        if profile["missed"] > 0.05 and self.case["PROPERTIES"] == "IDEAL":
            got = ", ".join(f"{key} {names[j] + ' ' if j is not None else ''}"
                            f"{profile[key] if j is None else profile[key][j]:.5g} "
                            f"instead of {number:g}" for key, j, number in targets)
            raise BuildError(
                f"block {unit.local_name}: no column found that meets the specifications; the closest is {got}, "
                f"at MOLE-RR {profile['MOLE-RR']:.3g} and MOLE-D {profile['MOLE-D']:.4g}. Use more "
                "stages, another FEED-STAGE or an easier specification")
        return profile

    def _start_column(self, unit, trays, profile, total):
        """Give every stage its start point. IDAES by itself starts all trays at the state of
        the feed, which fails for longer columns."""
        names, n = list(self.data), len(profile["T"])
        T, P, L, U, V, x, y = (profile[k] for k in ("T", "P", "L", "U", "V", "x", "y"))

        def start(block, flow, t, p, fractions):
            block.initialize(outlvl=QUIET, hold_state=False, state_args={
                "flow_mol": float(flow) / 3.6, "temperature": float(t), "pressure": float(p),
                "mole_frac_comp": {c: max(float(f), 1e-12) for c, f in zip(names, fractions)}})
            return block[0]

        top, bottom = unit.condenser.control_volume, unit.reboiler.control_volume
        leaving = [top.properties_out] + [t.properties_out for t in trays] + [bottom.properties_out]
        for i, block in enumerate(leaving):
            flow = L[i] + U[i] + V[i]
            state = start(block, flow, T[i], P[i], ((L[i] + U[i]) * x[i] + V[i] * y[i]) / flow)
            self._split(state, min(max(float(V[i] / flow), 1e-5), 1 - 1e-5))
        # What enters a stage is what leaves its neighbours
        entering = [(t.properties_in_liq, t.properties_in_vap) for t in trays]
        entering = [(None, top.properties_in)] + entering + [(bottom.properties_in, None)]
        for i, (liquid, vapour) in enumerate(entering):
            for block, j, phase, flow in ((liquid, i - 1, "Liq", L), (vapour, i + 1, "Vap", V)):
                if block is not None:
                    state = leaving[j][0]
                    self._split(start(
                        block, flow[j], value(state.temperature), P[j],
                        [value(state.mole_frac_phase_comp[phase, c]) for c in names]),
                        1e-5 if phase == "Liq" else 1 - 1e-5)
        if total:
            unit.condenser.reflux_ratio.set_value(float(profile["MOLE-RR"]))
        unit.reboiler.boilup_ratio.set_value(float(V[-1] / L[-1]))
        for cv in (top, bottom):
            cv.heat[0].set_value(value(
                sum(cv.properties_out[0].get_enthalpy_flow_terms(p)
                    - cv.properties_in[0].get_enthalpy_flow_terms(p) for p in ("Liq", "Vap"))))

    def _column_names(self, unit, b, sections, total):
        condenser, reboiler = unit.condenser, unit.reboiler
        top = condenser.control_volume.properties_out[0]
        distillate = condenser.distillate if total else condenser.vapor_outlet
        D, B = distillate.flow_mol[0], reboiler.bottoms.flow_mol[0]
        L, F = condenser.reflux.flow_mol[0], unit.feed.flow_mol[0]
        _named(unit, "MOLE-RR", L / D)
        _named(unit, "MOLE-D", D, KMOL_HR)
        _named(unit, "MOLE-B", B, KMOL_HR)
        _named(unit, "D:F", D / F)
        _named(unit, "MOLE-BR", reboiler.vapor_reboil.flow_mol[0] / B)
        _named(unit, "Q1", condenser.heat_duty[0], KW)
        _named(unit, "QN", reboiler.heat_duty[0], KW)
        _named_by_component(unit, "MOLE-FRAC-D", {
            c: distillate.mole_frac_comp[0, c] for c in self.data})
        _named_by_component(unit, "MOLE-FRAC-B", {
            c: reboiler.bottoms.mole_frac_comp[0, c] for c in self.data})
        _named_by_component(unit, "RECOV-D", {
            c: D * distillate.mole_frac_comp[0, c] / (F * unit.feed.mole_frac_comp[0, c])
            for c in self.data})
        _named(unit, "PRES1", top.pressure, BAR)
        unit.PRES1.fix(b["PRES1"])
        # Pressure drop per stage below the condenser, as DP-STAGE of RadFrac
        # IDAES passes the pressure down with the liquid, so deltaP of a tray is a rise if < 0
        unit.DP_STAGE = Var(initialize=b["DP-STAGE"], units=BAR)
        unit.DP_STAGE.fix()
        drops = [t.deltaP[0] for t in sections]
        for drop in drops:
            drop.set_value(-b["DP-STAGE"] * 1e5)
        unit.reboiler.deltaP[0].set_value(b["DP-STAGE"] * 1e5)
        rise = pyunits.convert(unit.DP_STAGE, pyunits.Pa)
        unit.stage_pressure = Constraint(range(len(drops)), rule=lambda u, i: drops[i] == -rise)
        unit.reboiler_pressure = Constraint(expr=unit.reboiler.deltaP[0] == rise)


def build_case(source, **changes):
    """IDAES flowsheet of a case, solved block by block.

    Args:
        source (String or Dict): Case file or its contents
        changes: Inputs to replace, such as **{"T1.NSTAGE": 14}

    Raises:
        Case.CaseError: The case is wrong or incomplete; the message lists what
        BuildError: A block has no solution; the message names it
    """
    case = Case.read(source)
    if changes:
        case = Case.check(Case.change(case, changes))
    logging.getLogger("idaes").setLevel(logging.ERROR)
    logging.getLogger("pyomo").setLevel(logging.ERROR)
    return Builder(case).build()


# -- results ---------------------------------------------------------------------------
def _stream(port):
    get = lambda key, i=0: value(port.vars[key][i])
    return {"TEMP": get("temperature") - T0, "PRES": get("pressure") / 1e5,
            "MOLE-FLOW": get("flow_mol") * 3.6,
            "MOLE-FRAC": {i[1]: value(x) for i, x in port.vars["mole_frac_comp"].items()}}


def _profile(unit, stages):
    """Temperature, pressure, flows and compositions of each stage, numbered as in RadFrac."""
    feed_tray = unit.config.feed_tray_location
    rows = []
    for stage in range(1, stages + 1):
        if stage == 1:
            state = unit.condenser.control_volume.properties_out[0]
        elif stage == stages:
            state = unit.reboiler.control_volume.properties_out[0]
        else:
            tray = stage - 1
            block = unit.feed_tray if tray == feed_tray else (
                unit.rectification_section if tray < feed_tray else unit.stripping_section)[tray]
            state = block.properties_out[0]
        rows.append({
            "STAGE": stage, "TEMP": value(state.temperature) - T0,
            "PRES": value(state.pressure) / 1e5,
            "L": value(state.flow_mol_phase["Liq"]) * 3.6,
            "V": value(state.flow_mol_phase["Vap"]) * 3.6,
            "X": {c: value(state.mole_frac_phase_comp["Liq", c]) for c in state.component_list},
            "Y": {c: value(state.mole_frac_phase_comp["Vap", c]) for c in state.component_list},
        })
    return rows


def results(m):
    """Streams and blocks of a solved case, in the units of the case file (plain data)."""
    m = getattr(m, "m", m)   # an IdaesModel or the flowsheet itself
    case, out = m.case, {"STREAMS": {}, "BLOCKS": {}}
    for name, port in m.stream_ports.items():
        out["STREAMS"][name] = _stream(port)
    for name, b in case["BLOCKS"].items():
        unit, row = m.fs.component(name), {"TYPE": b["TYPE"]}
        keys = Case.BLOCKS[b["TYPE"]].names() + ["DUTY", "TEMP", "PRES", "VFRAC", "WNET"]
        for key in dict.fromkeys(keys):
            var = unit.component(text(key))
            if var is None or var.ctype is not Var:
                continue
            if var.is_indexed():
                row[key] = {i: value(var[i]) for i in var}
            else:
                shift = T0 if key in ("TEMP", "T-HOT", "T-COLD") else 0
                row[key] = value(var) - shift
        if b["TYPE"] == "RADFRAC":
            row["PROFILE"] = _profile(unit, b["NSTAGE"])
        elif b["TYPE"] == "RCSTR":
            row["VOL"] = value(unit.volume[0])
        out["BLOCKS"][name] = row
    return out


def balance(m):
    """Largest relative error of the elements over the whole flowsheet.

    IPOPT saying "optimal" is not enough: this compares what enters and leaves the plant.
    """
    m = getattr(m, "m", m)
    case, r = m.case, results(m)
    made = {s for b in case["BLOCKS"].values() for _, s in Case.ports(b)[1]}
    used = {s for b in case["BLOCKS"].values() for _, s in Case.ports(b)[0]}
    entering, leaving = used - made, made - used
    data = {c: component_data(c) for c in case["COMPONENTS"]}
    flows = {}
    for sign, streams in ((1, entering), (-1, leaving)):
        for s in streams:
            row = r["STREAMS"][s]
            for c, x in row["MOLE-FRAC"].items():
                for e, n in data[c]["elements"].items():
                    total = flows.setdefault(e, [0.0, 0.0])
                    total[0] += sign * n * x * row["MOLE-FLOW"]
                    total[1] += n * x * row["MOLE-FLOW"] * (sign > 0)
    worst = max(abs(d) / max(t, 1e-6) for d, t in flows.values())
    return {"element_error": worst, "entering": sorted(entering), "leaving": sorted(leaving)}

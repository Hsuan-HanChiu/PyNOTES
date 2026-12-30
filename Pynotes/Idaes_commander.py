"""Connect PyNOTES to an IDAES flowsheet.

This is the IDAES counterpart of Aspen_commander.py. The vocabulary is the same:

    Aspen Plus                               IDAES
    aspen, path = link2aspen("a.apw")        model = link2idaes("a.py")
    aspen.Tree.FindNode(p).value = v         model.set(p, v)
    aspen.Engine.Run2(); get_status(aspen)   status = model.run()    (0 converged, 1 not)
    aspen.Tree.FindNode(p).value             model.get(p)
    TAC_cal(aspen)                           Idaes_economics.TAC_cal(model)
    Aspen_saving(...)                        Idaes_saving(model, "best.json.gz")

An IDAES "file" is a Python file with a function (default name: build) that returns
a Pyomo ConcreteModel holding an IDAES flowsheet with zero degrees of freedom.
"""
import hashlib
import importlib.util
import logging
import os
import re
import sys

from pyomo.environ import Block, ConcreteModel, Var, units as pyunits, value
from pyomo.network import Port
from pyomo.opt import check_optimal_termination

from idaes.core import FlowsheetBlockData, UnitModelBlockData
from idaes.core.solvers import get_solver
from idaes.core.util.model_statistics import degrees_of_freedom

from .Units import ATM_BAR, ZERO_C_K, Unit

log = logging.getLogger(__name__)

# Units with a zero of their own: the unit with the same step, and its value at that zero
_SHIFTED = {"degC": (pyunits.K, ZERO_C_K), "C": (pyunits.K, ZERO_C_K),
            "barg": (pyunits.bar, ATM_BAR)}


class IdaesLinkError(Exception):
    """The model or a path in it cannot be used as asked. The message says why."""


def load_module(filepath):
    """Import a Python file by path, with its own folder importable."""
    filepath = os.path.abspath(filepath)
    if not os.path.isfile(filepath):
        raise IdaesLinkError(f"Model file not found: {filepath}")
    folder = os.path.dirname(filepath)
    if folder not in sys.path:
        sys.path.append(folder)
    digest = hashlib.md5(filepath.encode()).hexdigest()[:8]
    name = "pynotes_model_" + digest
    spec = importlib.util.spec_from_file_location(name, filepath)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def parse_units(text):
    """Turn 'kW', 'kmol/hr' or 'J/mol/K' into Pyomo units. 'degC' and 'barg' are for _unit."""
    tokens = re.split(r"([*/])", text.replace(" ", "").replace("**", "^"))
    result, operator = None, "*"
    for token in tokens:
        if token in ("*", "/"):
            operator = token
            continue
        name, _, power = token.partition("^")
        try:
            unit = getattr(pyunits, name) ** (float(power) if power else 1)
        except (AttributeError, ValueError) as err:
            raise IdaesLinkError(f"Unknown unit '{token}' in '{text}'") from err
        if result is None:
            result = unit
        else:
            result = result * unit if operator == "*" else result / unit
    return result


def _unit(target):
    """(Pyomo units, shift) of a constant of Units.py, a text or Pyomo units."""
    if isinstance(target, Unit):
        target = target.name
    if not isinstance(target, str):
        return target, 0
    return _SHIFTED[target] if target in _SHIFTED else (parse_units(target), 0)


def to_units(component, target):
    """Value of a Pyomo component or expression in the target units.

    target: a constant of Units.py, a text such as 'kW', 'degC' or 'barg', or Pyomo units.
    'degC' and 'barg' are for a temperature or pressure, not for a difference of two.
    """
    number = value(component)
    if target is None:
        return number
    target, shift = _unit(target)
    return pyunits.convert_value(number, pyunits.get_units(component), target) - shift


def from_units(number, source, component):
    """The number, given in the source units, in the units of the component."""
    if source is None:
        return number
    source, shift = _unit(source)
    return pyunits.convert_value(number + shift, source, pyunits.get_units(component))


def _index(text):
    items = []
    for item in text.split(","):
        item = item.strip().strip("'\"")
        try:
            number = float(item)
            items.append(int(number) if number.is_integer() else number)
        except ValueError:
            items.append(item)
    return items[0] if len(items) == 1 else tuple(items)


class IdaesModel:
    """A linked IDAES flowsheet. Create it with link2idaes()."""

    def __init__(self, builder, build_args=None, solver_options=None, module=None):
        self._builder = builder
        self.module = module
        self.build_args = dict(build_args or {})
        self.solver_options = dict(solver_options or {})
        self.status = 1
        self.message = "not solved yet"
        self._built = {}
        self.rebuild()

    # -- building and state ---------------------------------------------------
    def rebuild(self, **changes):
        """Build and solve again, for structural inputs such as the number of trays.

        Flowsheets that converged are kept, so going back to one is quick.
        """
        build_args = {**self.build_args, **changes}
        key = repr(sorted(build_args.items()))
        if key in self._built:
            self.m, self._base = self._built[key]
            self.build_args = build_args
            self.reset()
            return self.run()
        m = self._builder(**build_args)
        if not isinstance(m, ConcreteModel):
            raise IdaesLinkError(
                f"The build function returned {type(m).__name__}, not a ConcreteModel"
            )
        dof = degrees_of_freedom(m)
        if dof != 0:
            raise IdaesLinkError(
                f"The flowsheet has {dof} degrees of freedom; fix or unfix variables "
                "in the build function until it has 0"
            )
        # Only now, so that build_args always describes the flowsheet in self.m
        self.m, self.build_args = m, build_args
        self.store_base()
        self.run()
        if self.status == 0:
            self.store_base()
            self._built[key] = (self.m, self._base)
        return self.status

    def _snapshot(self):
        return [(v, v.value, v.fixed) for v in self.m.component_data_objects(Var)]

    @staticmethod
    def _restore(snapshot):
        for var, number, fixed in snapshot:
            var.set_value(number, skip_validation=True)
            var.fixed = fixed

    def store_base(self):
        """Remember the present values as the start point for reset()."""
        self._base = self._snapshot()

    def reset(self):
        """Go back to the stored start point, so a run does not depend on earlier runs."""
        self._restore(self._base)

    # -- reading and writing --------------------------------------------------
    def find(self, path):
        """Find a variable, expression or port member, e.g. fs.F101.inlet.flow_mol[0]."""
        path = path.strip()
        match = re.fullmatch(r"(.+?)\.(\w+)(?:\[([^\[\]]*)\])?", path)
        if match:
            port = self.m.find_component(match.group(1))
            if port is not None and port.ctype is Port:
                name, index = match.group(2), match.group(3)
                if name not in port.vars:
                    raise IdaesLinkError(
                        f"Port {match.group(1)} has no '{name}'; it has {sorted(port.vars)}"
                    )
                member = port.vars[name]
                return self._pick(member, None if index is None else _index(index), path)
        component = self.m.find_component(path)
        if component is None:
            raise IdaesLinkError(f"Nothing in the flowsheet is called '{path}'")
        return self._pick(component, None, path)

    @staticmethod
    def _pick(component, index, path):
        if index is not None:
            if index not in component:
                raise IdaesLinkError(f"'{path}': index not found; valid: {list(component)[:8]}")
            return component[index]
        if component.is_indexed():
            keys = list(component)
            if len(keys) == 1:
                return component[keys[0]]
            raise IdaesLinkError(f"'{path}' needs an index; valid: {keys[:8]}")
        return component

    def get(self, path, units=None):
        """Read a value, in the units of the model unless units are given."""
        return float(to_units(self.find(path), units))

    def set(self, path, number, units=None):
        """Change an input. Only variables that are already fixed are inputs."""
        var = self.find(path)
        if not getattr(var, "is_variable_type", lambda: False)():
            raise IdaesLinkError(f"'{path}' is a calculated expression, not an input")
        if not var.fixed:
            raise IdaesLinkError(
                f"'{path}' is a result (not fixed), so setting it has no effect. "
                "See the inputs with describe()"
            )
        var.fix(float(from_units(number, units, var)))

    # -- solving --------------------------------------------------------------
    def run(self):
        """Solve the flowsheet. Returns 0 when converged and 1 when not, as for Aspen.

        If the solver cannot jump to the new inputs, they are changed in steps from the
        stored start point, which often helps with recycles.
        """
        start = self._snapshot()
        if self._solve() == 0:
            return self.status
        first_message = self.message
        for steps in (5, 20):
            self._restore(start)
            if self._solve_in_steps(steps) == 0:
                self.message += f" (inputs changed in {steps} steps)"
                return self.status
        # Do not leave a half-converged point behind as the next start point.
        self._restore(start)
        self.message = first_message
        log.info("IDAES run failed: %s", self.message)
        return self.status

    def _solve_in_steps(self, steps):
        """Move the inputs from the stored start point to their present values."""
        moves = [(var, old, var.value) for var, old, fixed in self._base
                 if fixed and var.fixed and var.value != old]
        same_inputs = all(var.fixed == fixed for var, _, fixed in self._base)
        if not moves or not same_inputs or any(old is None for _, old, _ in moves):
            return self.status
        self.reset()
        for step in range(1, steps + 1):
            for var, old, new in moves:
                var.set_value(new if step == steps else old + (new - old) * step / steps,
                              skip_validation=True)
            if self._solve() != 0:
                break
        return self.status

    def _solve(self):
        """One call of IPOPT from the present values."""
        self.status = 1
        dof = degrees_of_freedom(self.m)
        if dof != 0:
            self.message = f"not solved: {dof} degrees of freedom"
            return self.status
        solver = get_solver("ipopt", solver_options=self.solver_options)
        if not solver.available(exception_flag=False):
            raise IdaesLinkError("IPOPT not found. Run: idaes get-extensions")
        try:
            results = solver.solve(self.m, load_solutions=True)
            self.message = str(results.solver.termination_condition)
            if check_optimal_termination(results):
                self.status = 0
        except (ValueError, RuntimeError, ArithmeticError) as err:
            self.message = f"{type(err).__name__}: {err}"
        return self.status

    # -- looking around -------------------------------------------------------
    def units(self):
        """Unit models as [(name, block)], without looking inside a unit."""
        found = []

        def walk(block):
            for child in block.component_data_objects(Block, active=True, descend_into=False):
                if isinstance(child, UnitModelBlockData):
                    found.append((child.name, child))
                elif isinstance(child, FlowsheetBlockData) or not hasattr(child, "config"):
                    walk(child)

        walk(self.m)
        return found

    def describe(self):
        """Units, inputs (fixed variables) and status, as plain data."""
        inputs, seen = [], set()

        def add(path, var):
            if id(var) in seen or not getattr(var, "fixed", False):
                return
            seen.add(id(var))
            unit = pyunits.get_units(var)
            inputs.append({
                "path": path, "value": var.value,
                "units": str(unit) if unit is not None else "dimensionless",
                "lb": var.lb, "ub": var.ub,
            })

        for _, unit in self.units():
            for port in unit.component_objects(Port, descend_into=True):
                for name, member in port.vars.items():
                    for index in member:
                        text = ",".join(map(str, index)) if isinstance(index, tuple) else index
                        key = "" if index is None else f"[{text}]"
                        if member[index].is_variable_type():
                            add(f"{port.name}.{name}{key}", member[index])
            # Short names first, so that heat_duty wins over control_volume.heat
            for var in unit.component_objects(Var, descend_into=False):
                for index in var:
                    add(var[index].name if not var.is_reference()
                        else f"{var.name}[{index}]", var[index])
            for var in unit.component_data_objects(Var, descend_into=True):
                add(var.name, var)
        return {
            "status": self.status, "message": self.message,
            "degrees_of_freedom": degrees_of_freedom(self.m),
            "build_args": self.build_args,
            "units": [
                {"name": name, "type": type(block).__name__.replace("Scalar", "", 1).lstrip("_"),
                 "ports": [p.local_name for p in block.component_objects(Port, descend_into=False)]}
                for name, block in self.units()
            ],
            "inputs": inputs,
        }


def link2idaes(source, build="build", build_args=None, solver_options=None):
    """Link to an IDAES flowsheet and solve it once.

    Args:
        source: Path of a Python file, a build function, a ready ConcreteModel, or a case of
            Case.py (path of a .json file or a dict), whose build_args are {"T1.NSTAGE": 14}
        build (String): Name of the build function in the file
        build_args (Dict): Arguments for the build function
        solver_options (Dict): IPOPT options

    Returns:
        IdaesModel: Check .status (0 converged, 1 not) before reading results
    """
    if isinstance(source, ConcreteModel):
        if build_args:
            raise IdaesLinkError("build_args need a build function, not a finished model")

        def finished(**changes):
            if changes:
                raise IdaesLinkError("A finished model cannot be rebuilt; link a build function")
            return source

        return IdaesModel(finished, solver_options=solver_options)
    if callable(source):
        return IdaesModel(source, build_args, solver_options)
    if isinstance(source, dict) or str(source).endswith(".json"):
        from . import Case
        from .Idaes_case import build_case

        case = Case.read(source)
        # A case is built solved; a column does not stand a large first step away from that
        return IdaesModel(lambda **changes: build_case(case, **changes), build_args,
                          {"max_iter": 300, "bound_push": 1e-8, "mu_init": 1e-6,
                           **(solver_options or {})})
    module = load_module(source)
    builder = getattr(module, build, None)
    if not callable(builder):
        raise IdaesLinkError(f"{source} has no function '{build}'")
    return IdaesModel(builder, build_args, solver_options, module)


def Idaes_saving(model, filename):
    """Save the state of the flowsheet (all values). Load it with idaes from_json."""
    from idaes.core.util.model_serializer import to_json

    to_json(model.m, fname=filename, gz=filename.endswith(".gz"), human_read=True)
    return os.path.abspath(filename)

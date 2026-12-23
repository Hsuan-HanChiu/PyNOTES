"""Optimize an IDAES flowsheet with the PyNOTES algorithms, or directly with IPOPT.

pso, sa, bo and nsga2 call Pso.py, SA.py, Bayesian.py and NSGA2.py unchanged and treat
the flowsheet as a black box, as with Aspen Plus. They search in variables scaled to
0..1, because the Bayesian kernel length and the NSGA2 mutation step are fixed numbers.
ipopt uses the equations of the flowsheet, so it is faster, but it needs a smooth
objective. The TAC is not smooth (utility levels, size limits), so ipopt refuses it.
"""
import contextlib
import csv
import json
import math
import os
import random
import sys

import numpy as np
from pyomo.environ import Block, Constraint, Objective, maximize, minimize, value

from .Idaes_commander import IdaesLinkError, Idaes_saving, parse_units, to_units
from .Idaes_economics import CostingError, cost_report

METHODS = ("pso", "sa", "bo", "nsga2", "ipopt")


class _Problem:
    """Turns a point x into a flowsheet run, an objective and a line in the history."""

    def __init__(self, model, variables, objectives, constraints, costing):
        self.history_file = None
        self.model, self.constraints, self.costing = model, constraints, costing
        self.objectives = [self._objective(o) for o in objectives]
        self.variables = variables
        for v in variables:
            if ("path" in v) == ("build_arg" in v):
                raise ValueError(f"Variable needs either 'path' or 'build_arg': {v}")
            if not v["lb"] < v["ub"]:
                raise ValueError(f"lb must be below ub: {v}")
        self.names = [v.get("name") or v.get("path") or v["build_arg"] for v in variables]
        self.lb = np.array([v["lb"] for v in variables], dtype=float)
        self.ub = np.array([v["ub"] for v in variables], dtype=float)
        self.history, self._cache = [], {}

        if model.status != 0:
            raise IdaesLinkError(f"The start point does not converge: {model.message}")
        # Scale of each objective, so that penalties always exceed real values
        self.scale = [max(abs(self._value(o)), 1e-6) for o in self.objectives]
        for c in constraints:
            if "path" not in c or not ("lb" in c or "ub" in c):
                raise ValueError(f"Constraint needs 'path' and 'lb' or 'ub': {c}")
            model.get(c["path"], c.get("units"))    # a wrong path fails here, not in a run

    def _objective(self, spec):
        if spec == "TAC" or callable(spec):
            return {"kind": spec, "sign": 1, "name": "TAC" if spec == "TAC" else spec.__name__}
        sense = spec.get("sense", "min")
        if sense not in ("min", "max"):
            raise ValueError(f"sense must be min or max, not {sense}")
        sign = 1 if sense == "min" else -1
        if "function" in spec:
            function = getattr(self.model.module, spec["function"], None)
            if function is None:
                raise ValueError(f"The model file has no function '{spec['function']}'")
            return {"kind": function, "sign": sign, "name": spec["function"]}
        return {"kind": "path", "sign": sign, "name": spec["path"], "spec": spec}

    def _value(self, objective):
        """Objective in its own sense and units."""
        kind = objective["kind"]
        if kind == "TAC":
            report = cost_report(self.model, **self.costing)
            if report["errors"]:
                raise CostingError(str(report["errors"]))
            return report["TAC"]
        if kind == "path":
            return self.model.get(objective["name"], objective["spec"].get("units"))
        return float(value(kind(self.model)))

    def round(self, x):
        out = []
        for number, spec, lb, ub in zip(x, self.variables, self.lb, self.ub):
            number = float(np.clip(round(float(number), spec.get("decimal", 6)), lb, ub))
            out.append(int(number) if "build_arg" in spec and number.is_integer() else number)
        return tuple(out)

    def unscale(self, z):
        return self.lb + np.clip(np.asarray(z, dtype=float), 0, 1) * (self.ub - self.lb)

    def apply(self, x):
        """Set the inputs and solve. Always starts from the same stored point."""
        changes = {v["build_arg"]: n for v, n in zip(self.variables, x) if "build_arg" in v}
        if any(self.model.build_args.get(k) != n for k, n in changes.items()):
            if self.model.rebuild(**changes) != 0:
                return 1
        self.model.reset()
        for v, number in zip(self.variables, x):
            if "path" in v:
                self.model.set(v["path"], number, v.get("units"))
        return self.model.run()

    def violations(self):
        found = {}
        for c in self.constraints:
            number = self.model.get(c["path"], c.get("units"))
            for bound, excess in (("lb", c.get("lb", -math.inf) - number),
                                  ("ub", number - c.get("ub", math.inf))):
                # Tolerance 1e-6 relative, for bounds that a solver holds active
                size = max(abs(c.get(bound, 0)), 1e-6)
                if excess > 1e-6 * size:
                    found[c.get("name", c["path"])] = excess / size
        return found

    def evaluate(self, x, exact=False):
        """Run one point. Returns its history line, with 'scores' to be minimized."""
        x = tuple(map(float, x)) if exact else self.round(x)
        if x in self._cache:
            return self._cache[x]
        line = {"run": len(self.history) + 1, "x": x, "status": 1, "message": "",
                "objectives": None, "feasible": False, "violation": math.inf}
        try:
            line["status"] = self.apply(x)
            line["message"] = self.model.message
            if line["status"] == 0:
                violated = self.violations()
                line["violation"] = sum(violated.values())
                line["objectives"] = [self._value(o) for o in self.objectives]
                if not all(map(math.isfinite, line["objectives"])):
                    raise ArithmeticError("objective is not finite")
                line["feasible"] = not violated
                if violated:
                    line["message"] = "violates " + ", ".join(violated)
        except (CostingError, ArithmeticError) as err:
            line.update(objectives=None, feasible=False, message=str(err))
        except Exception as err:  # a build function may fail for some structures
            if not any("build_arg" in v for v in self.variables):
                raise
            line["message"] = f"{type(err).__name__}: {err}"
        if line["feasible"]:
            line["scores"] = [o["sign"] * f for o, f in zip(self.objectives, line["objectives"])]
        elif line["objectives"] is not None:
            # Worse than any feasible point, and better when closer to the limit
            line["scores"] = [1e3 * max(s, 1) * (1 + min(line["violation"], 100))
                              for s in self.scale]
        else:
            line["scores"] = [1e6 * max(s, 1) for s in self.scale]
        self.history.append(line)
        self._cache[x] = line
        self._write(line)
        print(f"run {line['run']}: {dict(zip(self.names, x))} -> "
              f"{line['objectives']} {'' if line['feasible'] else line['message']}")
        return line


    def start_history(self, filename):
        self.history_file = filename
        with open(filename, "w", newline="") as f:
            csv.writer(f).writerow(["run"] + self.names + [o["name"] for o in self.objectives]
                                   + ["status", "feasible", "message"])

    def _write(self, line):
        """One line at a time, so that an interrupted search keeps its runs."""
        if self.history_file is None:
            return
        with open(self.history_file, "a", newline="") as f:
            csv.writer(f).writerow([
                line["run"], *line["x"], *(line["objectives"] or [""] * len(self.objectives)),
                line["status"], line["feasible"], line["message"]])


def _dominates(a, b):
    return all(p <= q for p, q in zip(a, b)) and any(p < q for p, q in zip(a, b))


def _black_box(problem, method, iterations, population, folder):
    """Call one of the original PyNOTES optimizers."""
    n = len(problem.names)
    ones, zeros, decimal = [1.0] * n, [0.0] * n, [6] * n
    raw = os.path.join(folder, "algorithm_log")
    label = ["num of runs"] + [f"{name} (0..1)" for name in problem.names] + ["score"]
    scale = problem.scale[0]

    def score(z):
        return problem.evaluate(problem.unscale(z))["scores"][0] / scale

    if method == "pso":
        from .Pso import PSO, optimize
        engine, function = PSO(d=n, size=population, c1=1.5, c2=1.5), score
    elif method == "sa":
        from .SA import SA, optimize
        start = np.random.uniform(size=n)
        engine = SA(T0=0.1, Tf=1e-3, k=0.7, step=[0.2] * n, index=[1] * n, X_init=start)
        function = score
    elif method == "bo":
        from .Bayesian import GaussianProcess, optimize, rbf_kernel
        engine = GaussianProcess(lambda a, b: rbf_kernel(a, b, length_scale=0.3), noise=1e-6)

        def function(z):
            # The process assumes values near 0 with variance 1; penalties would swamp it
            return math.asinh(score(z)) - math.asinh(1.0)
    else:
        from .NSGA2 import NSGA, optimize
        engine = NSGA(pop_size=population, mutation_rate=0.2)

        def function(z):
            return list(problem.evaluate(problem.unscale(z))["scores"])
    optimize(iterations, ones, zeros, decimal, function, engine, raw, raw, label)


def _ipopt(problem):
    """Let IPOPT move the inputs itself. Returns the optimal point."""
    from idaes.core.solvers import get_solver
    from pyomo.opt import check_optimal_termination

    model, objective = problem.model, problem.objectives[0]
    if objective["kind"] == "TAC":
        raise ValueError("ipopt needs a smooth objective; use pso, sa or bo for the TAC")
    if any("build_arg" in v for v in problem.variables):
        raise ValueError("ipopt cannot change build arguments; use pso, sa or bo")
    model.reset()
    extra = model.m._pynotes_optimize = Block()
    moved = []
    try:
        for v in problem.variables:
            var = model.find(v["path"])
            old = (var, var.lb, var.ub)
            bounds = []
            for bound in (v["lb"], v["ub"]):        # through set(), for its unit handling
                model.set(v["path"], bound, v.get("units"))
                bounds.append(var.value)
            moved.append(old)
            var.setlb(bounds[0])
            var.setub(bounds[1])
            var.unfix()
            var.set_value(min(max(next(s[1] for s in model._base if s[0] is var),
                                  bounds[0]), bounds[1]))
        extra.limits = Constraint(range(2 * len(problem.constraints)))
        for i, c in enumerate(problem.constraints):
            component = model.find(c["path"])
            for j, key in enumerate(("lb", "ub")):
                if key in c:
                    limit = _to_model_units(c[key], c.get("units"), component)
                    extra.limits[2 * i + j] = (
                        component >= limit if key == "lb" else component <= limit)
        expression = (model.find(objective["name"]) if objective["kind"] == "path"
                      else objective["kind"](model))
        if not hasattr(expression, "is_expression_type"):
            raise ValueError("For ipopt the objective function must return a Pyomo expression "
                             "(do not call value() or model.get() in it)")
        start = abs(value(expression))
        extra.objective = Objective(
            expr=expression / max(start, 1e-6),
            sense=minimize if objective["sign"] > 0 else maximize)
        solver = get_solver("ipopt", solver_options=model.solver_options)
        results = solver.solve(model.m, load_solutions=False)
        if not check_optimal_termination(results):
            raise IdaesLinkError(
                f"ipopt stopped: {results.solver.termination_condition}. Try another start "
                "point in the build function, wider bounds, or method pso")
        model.m.solutions.load_from(results)
        return [model.get(v["path"], v.get("units")) for v in problem.variables]
    finally:
        model.m.del_component(extra)
        for var, lb, ub in moved:
            var.setlb(lb)
            var.setub(ub)
            var.fix()
        model.reset()


def _to_model_units(number, units, component):
    from pyomo.environ import units as pyunits

    if units is None:
        return number
    own = pyunits.get_units(component)
    if units in ("degC", "C"):
        return pyunits.convert_value(number + 273.15, pyunits.K, own)
    return pyunits.convert_value(number, parse_units(units), own)


def optimize_idaes(model, variables, objective="TAC", constraints=(), method="pso",
                   iterations=15, population=12, seed=0, costing=None, folder="pynotes_run"):
    """Optimize a linked IDAES flowsheet.

    Args:
        model (IdaesModel): From link2idaes, converged
        variables (List): {"path" or "build_arg", "lb", "ub", "decimal", "units", "name"}
        objective: "TAC"; {"path", "sense", "units"}; {"function", "sense"} for a function
            f(model) in the model file; or a Python function f(model) to minimize.
            nsga2 takes a list of two or more of these.
        constraints (List): {"path", "lb" and/or "ub", "units", "name"}
        method (String): pso, sa, bo, nsga2 or ipopt
        iterations (Int): Iterations; for sa the runs at each temperature
        population (Int): Points per iteration, pso and nsga2 only
        costing (Dict): Options for Idaes_economics.cost_report
        folder (String): Results folder; must be new or empty

    Returns:
        Dict: The best feasible point (or the Pareto points), also in folder/result.json.
        The model is left at the best point. "converged" is False if nothing was feasible.
    """
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}")
    objectives = list(objective) if isinstance(objective, (list, tuple)) else [objective]
    if (method == "nsga2") != (len(objectives) > 1):
        raise ValueError("nsga2 needs two or more objectives; the other methods need one")
    if iterations < 2 or population < 2:
        raise ValueError("iterations and population must be at least 2")
    problem = _Problem(model, list(variables), objectives, list(constraints), dict(costing or {}))
    # The algorithms append to their logs, so old results would be mixed in
    if os.path.isdir(folder) and os.listdir(folder):
        raise FileExistsError(f"Results folder is not empty: {os.path.abspath(folder)}")
    os.makedirs(folder, exist_ok=True)
    problem.start_history(os.path.join(folder, "history.csv"))
    np.random.seed(seed)
    random.seed(seed)

    with contextlib.redirect_stdout(sys.stderr):  # keeps stdout clean for JSON
        if method == "ipopt":
            # Rounding could step over a constraint that holds exactly at the optimum
            problem.evaluate(_ipopt(problem), exact=True)
        else:
            _black_box(problem, method, iterations, population, folder)

    feasible = [h for h in problem.history if h["feasible"]]
    result = {
        "converged": bool(feasible), "method": method, "seed": seed,
        "objective": [o["name"] for o in problem.objectives],
        "runs": len(problem.history), "feasible_runs": len(feasible),
        "failed_runs": sum(h["status"] != 0 for h in problem.history),
        "folder": os.path.abspath(folder),
    }

    def point(h):
        return {"variables": dict(zip(problem.names, h["x"])),
                "objectives": dict(zip(result["objective"], h["objectives"]))}

    if not feasible:
        closest = min(problem.history, key=lambda h: h["violation"])
        result["closest"] = {"variables": dict(zip(problem.names, closest["x"])),
                             "why": closest["message"]}
    elif method == "nsga2":
        front = [h for h in feasible
                 if not any(_dominates(g["scores"], h["scores"]) for g in feasible)]
        result["pareto"] = [point(h) for h in sorted(front, key=lambda h: h["scores"])]
    else:
        best = min(feasible, key=lambda h: h["scores"][0])
        result["best"] = point(best)
        result["at_bound"] = [
            name for name, x, lb, ub in zip(problem.names, best["x"], problem.lb, problem.ub)
            if min(x - lb, ub - x) <= 1e-6 * (ub - lb)]
        if problem.apply(best["x"]) != 0:
            raise IdaesLinkError(f"The best point did not converge again: {model.message}")
        result["constraints"] = {
            c.get("name", c["path"]): model.get(c["path"], c.get("units"))
            for c in problem.constraints}
        Idaes_saving(model, os.path.join(folder, "best_state.json.gz"))
    with open(os.path.join(folder, "result.json"), "w") as f:
        json.dump(result, f, indent=2)
    return result

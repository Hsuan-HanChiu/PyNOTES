"""Process design from one case file: python -m Pynotes.Design --help

    check, blocks   the case file and what it can contain        needs nothing
    run, scan       IDAES: streams, blocks, a table over inputs
    cost, optimize  IDAES: total annual cost, best inputs
    aspen           write the Aspen Plus input file              needs no Aspen Plus
    verify          run it in Aspen Plus and compare             needs Aspen Plus

Inputs and results are named as in the case file: T1.MOLE-RR, T1.MOLE-FRAC-D.benzene,
F.TEMP, D.MOLE-FLOW. Every command prints one JSON object on stdout; progress goes to
stderr. Exit code: 0 success, 1 not converged or nothing feasible, 2 wrong input.
"""
import argparse
import contextlib
import itertools
import json
import os
import sys

from . import Case

STREAM_RESULTS = {"TEMP": ("temperature", "degC"), "PRES": ("pressure", "bar"),
                  "MOLE-FLOW": ("flow_mol", "kmol/hr"), "MOLE-FRAC": ("mole_frac_comp", None)}
TEMPERATURES = ("TEMP", "T-HOT", "T-COLD")


def link(source, changes=None):
    """IdaesModel of a case, with some inputs replaced."""
    from .Idaes_commander import link2idaes

    case = Case.read(source)
    if changes:
        case = Case.check(Case.change(case, changes))
    return link2idaes(case)


def where(model, name):
    """{"path", "units"} in the IDAES model for a name such as T1.QN or D.MOLE-FRAC.benzene."""
    from pyomo.environ import Var

    from .Idaes_case import text

    m = model.m
    block, _, rest = name.partition(".")
    key, _, component = rest.partition(".")
    index = f"[{component}]" if component else ""
    if block in m.case["BLOCKS"]:
        unit = m.fs.component(block)
        b = m.case["BLOCKS"][block]
        if b["TYPE"] == "FSPLIT" and key == "FRAC" and component in b["OUT"]:
            return {"path": f"fs.{block}.split_fraction[0,{component}]"}
        var = unit.component(text(key))
        if var is None or var.ctype is not Var:
            known = [v.local_name.replace("_", "-") for v in unit.component_objects(
                Var, descend_into=False) if v.local_name.isupper()]
            raise Case.CaseError(f"'{name}': {block} has no result {key}; it has {sorted(known)}")
        if var.is_indexed() and component not in var:
            raise Case.CaseError(f"'{name}' needs one of {list(var)}, such as {block}.{key}."
                                 f"{list(var)[0]}")
        found = {"path": f"fs.{block}.{text(key)}{index}"}
        return {**found, "units": "degC"} if key in TEMPERATURES else found
    if block in m.stream_ports:
        if key not in STREAM_RESULTS or (key == "MOLE-FRAC") != (component in m.case["COMPONENTS"]):
            raise Case.CaseError(f"'{name}': a stream has TEMP, PRES, MOLE-FLOW and "
                                 "MOLE-FRAC.component")
        member, units = STREAM_RESULTS[key]
        inside = f"[0,{component}]" if component else "[0]"
        return {"path": f"{m.stream_ports[block].name}.{member}{inside}", "units": units}
    raise Case.CaseError(f"'{name}' is not a block or stream of this case")


def get(model, name):
    return model.get(**where(model, name))


def _input(model, spec):
    """An optimization variable of a case as one of Idaes_optimize. An input that is a variable
    of the model is changed in place; others, such as NSTAGE, need a new model."""
    spec = dict(spec)
    name = spec.pop("input")
    Case.change(model.m.case, {name: spec["lb"]})   # says if there is no such input
    head, _, key = name.partition(".")
    if head in model.m.case["STREAMS"]:
        from .Idaes_case import text
        unit = model.m.fs.component(head)
        var = unit.component(text(key)) if unit is not None else None
        place = {"path": f"fs.{head}.{text(key)}"}
        if key == "TEMP":
            place["units"] = "degC"
    else:
        try:
            place = where(model, name)
            var = model.find(place["path"])
        except Case.CaseError:
            var = None
    if var is None or var.is_indexed() or not var.fixed:
        return {"build_arg": name, "name": name, **spec}
    return {**place, "name": name, **spec}


def summary(model):
    """Results of a solved case and the element balance as a check."""
    from .Idaes_case import balance, results

    out = {"status": model.status, "message": model.message}
    if model.status == 0:
        out["balance"] = balance(model)
        out.update(results(model))
    return out


def scan(source, inputs, read=(), costing=None):
    """Run every combination of some inputs.

    Args:
        inputs (Dict): {"T1.NSTAGE": [12, 16, 20], ...}
        read (List): Results for the table, such as ["T1.QN", "TAC"]
    """
    from .Idaes_economics import TAC_cal

    rows, names, model = [], list(inputs), None
    for numbers in itertools.product(*inputs.values()):
        changes = dict(zip(names, numbers))
        row = {**changes, "status": 1}
        try:
            if model is None:
                model = link(source, changes)
            else:
                model.rebuild(**changes)
            row["status"] = model.status
            if model.status == 0:
                for name in read:
                    row[name] = (TAC_cal(model, **(costing or {})) if name == "TAC"
                                 else get(model, name))
        except Exception as err:   # one impossible point must not end the table
            row["status"], row["message"] = 1, f"{type(err).__name__}: {err}"
        rows.append(row)
        print(row, file=sys.stderr)
    out = {"rows": rows, "failed": sum(r["status"] != 0 for r in rows)}
    good = [r for r in rows if r["status"] == 0 and "TAC" in r]
    if good:
        out["lowest_TAC"] = min(good, key=lambda r: r["TAC"])
    return out


def optimize(config, folder, here="."):
    """Optimize a case as a dict describes it, with the names of the case file.

    The best case is written to folder/best_case.json, ready for run, cost and aspen.
    """
    from .Idaes_optimize import optimize_idaes

    config = dict(config)
    source = config.pop("case")
    if isinstance(source, str):
        source = os.path.join(here, source)
    model = link(source)
    case = model.m.case

    def result(spec):
        if not isinstance(spec, dict):
            return spec
        spec = dict(spec)
        name = spec.pop("result")
        return {**where(model, name), "name": name, **spec}

    variables = [_input(model, v) for v in config.pop("variables")]
    objective = config.pop("objective", "TAC")
    objective = [result(o) for o in objective] if isinstance(objective, list) else result(objective)
    if config.get("method") == "ipopt":
        # Tried on columns: it failed, or stopped at a point that was not the optimum
        raise Case.CaseError("ipopt is not reliable for cases; use pso, sa, bo, nsga2 or scan. For "
                             "the least duty of a column give its purities as specifications")
    model.solver_options.update(config.pop("solver_options", {}))
    out = optimize_idaes(model, variables, objective=objective,
                         constraints=[result(c) for c in config.pop("constraints", [])],
                         folder=folder, **config)
    if out["converged"] and "best" in out:
        best = Case.change(case, out["best"]["variables"])
        out["best_case"] = save(best, os.path.join(folder, "best_case.json"))
        out["results"] = summary(model)
        with open(os.path.join(folder, "result.json"), "w") as f:
            json.dump(out, f, indent=2)
    return out


def save(case, filename):
    with open(filename, "w") as f:
        json.dump(case, f, indent=2)
        f.write("\n")
    return os.path.abspath(filename)


def describe(kind=None):
    """Block types with their ports and inputs, from Case.BLOCKS."""
    def one(b):
        return {"what": b.text, "IN": b.ins or "list of streams", "OUT": b.outs or "list of streams",
                "must_give": b.needs, "optional": b.optional,
                "exactly": [{"count": n, "of": group} for n, group in b.pick]}

    if kind is not None and kind not in Case.BLOCKS:
        raise Case.CaseError(f"no block type {kind}; there are {sorted(Case.BLOCKS)}")
    return {k: one(b) for k, b in Case.BLOCKS.items() if kind in (None, k)}


# -- command line ------------------------------------------------------------------------
def _pairs(items):
    out = {}
    for item in items or []:
        name, equals, raw = item.partition("=")
        if not equals:
            raise ValueError(f"expected NAME=VALUE, got '{item}'")
        try:
            out[name] = json.loads(raw)
        except json.JSONDecodeError:
            out[name] = raw
    return out


def _changed(args):
    """The case with --set, stored with --save."""
    case = Case.read(args.case)
    changes = _pairs(args.set)
    if changes:
        case = Case.check(Case.change(case, changes))
    if args.save:
        save(case, args.save)
    return case


def _do_check(args):
    case = _changed(args)
    return {"ok": True, "order": Case.order(case), "recycle_guesses": Case.tears(case)}, 0


def _do_blocks(args):
    return describe(args.type), 0


def _do_run(args):
    model = link(_changed(args))
    if args.get and model.status == 0:
        return {"status": 0, "values": {n: get(model, n) for n in args.get}}, 0
    return summary(model), model.status


def _do_cost(args):
    from .Idaes_economics import cost_report

    report = cost_report(link(_changed(args)), **_pairs(args.option))
    return report, 1 if report["errors"] else 0


def _do_scan(args):
    inputs = _pairs(args.over)
    if not all(isinstance(v, list) for v in inputs.values()):
        raise ValueError("--over needs a list, such as T1.NSTAGE=[12,16,20]")
    out = scan(_changed(args), inputs, args.get or ["TAC"], _pairs(args.option))
    return out, 0 if out["failed"] < len(out["rows"]) else 1


def _do_optimize(args):
    with open(args.config) as f:
        config = json.load(f)
    out = optimize(config, args.out, os.path.dirname(os.path.abspath(args.config)))
    return out, 0 if out["converged"] else 1


def _do_aspen(args):
    from .Aspen_case import write

    case = _changed(args)
    first = None if args.no_start else summary(link(case))
    if first is not None and first["status"] != 0:
        return {"error": f"IDAES did not converge: {first['message']}"}, 1
    return write(case, args.out, first, args.version), 0


def _do_verify(args):
    from .Aspen_case import verify

    out = verify(_changed(args), args.out, args.version)
    return out, 0 if out["converged"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m Pynotes.Design",
                                     description="Design a process from one case file")
    commands = parser.add_subparsers(dest="command", required=True)

    def with_case(name, function, text):
        p = commands.add_parser(name, help=text)
        p.add_argument("case", help="case file (.json)")
        p.add_argument("--set", action="append", metavar="NAME=VALUE",
                       help="change an input, such as T1.MOLE-RR=2.5")
        p.add_argument("--save", metavar="NEW.json", help="store the case with the changes")
        p.set_defaults(do=function)
        return p

    p = commands.add_parser("blocks", help="block types and their inputs")
    p.add_argument("type", nargs="?")
    p.set_defaults(do=_do_blocks)
    with_case("check", _do_check, "find mistakes in a case, without solving")
    p = with_case("run", _do_run, "solve with IDAES")
    p.add_argument("--get", action="append", metavar="NAME", help="only this result")
    p = with_case("cost", _do_cost, "total annual cost by unit")
    p.add_argument("--option", action="append", metavar="NAME=VALUE",
                   help="CEPCI, payback, column_f_factor, ...")
    p = with_case("scan", _do_scan, "run every combination of some inputs")
    p.add_argument("--over", action="append", required=True, metavar="NAME=[...]")
    p.add_argument("--get", action="append", metavar="NAME", help="result or TAC (default)")
    p.add_argument("--option", action="append", metavar="NAME=VALUE")
    p = commands.add_parser("optimize", help="optimize as described in a JSON file")
    p.add_argument("config")
    p.add_argument("--out", required=True, help="new folder for the results")
    p.set_defaults(do=_do_optimize)
    p = with_case("aspen", _do_aspen, "write the Aspen Plus input file")
    p.add_argument("--out", required=True, metavar="FILE.inp")
    p.add_argument("--version", default="V14", help="Aspen Plus version")
    p.add_argument("--no-start", action="store_true", help="without the IDAES start values")
    p = with_case("verify", _do_verify, "run in Aspen Plus and compare with IDAES")
    p.add_argument("--out", required=True, help="new folder for the files")
    p.add_argument("--version", default="V14", help="Aspen Plus version")

    args = parser.parse_args(argv)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            out, code = args.do(args)
    except ImportError as err:
        out, code = {"error": f"{err}. For IDAES: pip install -e \".[idaes]\" && "
                              "idaes get-extensions. For Aspen Plus: pip install pywin32"}, 2
    except Exception as err:
        out, code = {"error": f"{type(err).__name__}: {err}"}, 2
    json.dump(out, sys.stdout, indent=2, default=str)
    print()
    return code


if __name__ == "__main__":
    sys.exit(main())

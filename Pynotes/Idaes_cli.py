"""Command line for the IDAES tools: python -m Pynotes.Idaes_cli --help

Every command prints one JSON object on stdout; solver and progress text goes to
stderr. Exit code: 0 success, 1 not converged or no feasible point, 2 wrong input.
"""
import argparse
import contextlib
import json
import logging
import os
import sys


def _pairs(items):
    out = {}
    for item in items or []:
        name, equals, text = item.rpartition("=")
        if not equals:
            raise ValueError(f"Expected NAME=VALUE, got '{item}'")
        try:
            out[name] = json.loads(text)
        except json.JSONDecodeError:
            out[name] = text
    return out


def _number_with_units(raw):
    """25 or "25 degC"."""
    if isinstance(raw, str):
        number, _, units = raw.strip().partition(" ")
        return float(number), units.strip() or None
    return float(raw), None


def check(args):
    import idaes
    import pyomo
    from idaes.core.solvers import get_solver

    ready = bool(get_solver("ipopt").available(exception_flag=False))
    out = {"python": sys.version.split()[0], "idaes": str(idaes.__version__),
           "pyomo": str(pyomo.__version__), "ipopt": ready}
    if not ready:
        out["fix"] = "idaes get-extensions"
    return out, 0 if ready else 1


def _link(args):
    from .Idaes_commander import link2idaes

    model = link2idaes(args.model, args.build, _pairs(args.build_arg))
    changes = _pairs(getattr(args, "set", None))
    if changes and model.status == 0:
        for path, raw in changes.items():
            model.set(path, *_number_with_units(raw))
        model.run()
    return model


def inspect(args):
    model = _link(args)
    return model.describe(), model.status


def run(args):
    model = _link(args)
    out = {"status": model.status, "message": model.message}
    if model.status == 0:
        out["values"] = {}
        for item in args.get or []:
            path, _, units = item.partition(" ")
            out["values"][item] = model.get(path, units.strip() or None)
        if args.save:
            from .Idaes_commander import Idaes_saving
            out["saved"] = Idaes_saving(model, args.save)
    return out, model.status


def cost(args):
    from .Idaes_economics import cost_report

    report = cost_report(_link(args), **_pairs(args.option))
    return report, 1 if report["errors"] else 0


def optimize(args):
    from .Idaes_commander import link2idaes
    from .Idaes_optimize import optimize_idaes

    with open(args.config) as f:
        config = json.load(f)
    here = os.path.dirname(os.path.abspath(args.config))
    model = link2idaes(os.path.join(here, config.pop("model")), config.pop("build", "build"),
                       config.pop("build_args", None), config.pop("solver_options", None))
    result = optimize_idaes(model, folder=args.out, **config)
    return result, 0 if result["converged"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m Pynotes.Idaes_cli",
                                     description="Run, cost and optimize IDAES flowsheets")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="is IDAES and IPOPT ready").set_defaults(do=check)

    def with_model(name, function, text):
        p = commands.add_parser(name, help=text)
        p.add_argument("model", help="Python file with a build function")
        p.add_argument("--build", default="build", help="name of the build function")
        p.add_argument("--build-arg", action="append", metavar="NAME=VALUE")
        p.set_defaults(do=function)
        return p

    with_model("inspect", inspect, "list units, inputs and status")
    for name, function, text in (("run", run, "change inputs, solve, read values"),
                                 ("cost", cost, "total annual cost by unit")):
        p = with_model(name, function, text)
        p.add_argument("--set", action="append", metavar="PATH=VALUE",
                       help="for example 'fs.H101.outlet.temperature[0]=95 degC'")
        if name == "run":
            p.add_argument("--get", action="append", metavar="PATH",
                           help="value to print; add units after a space")
            p.add_argument("--save", help="file for the solved state (.json.gz)")
        else:
            p.add_argument("--option", action="append", metavar="NAME=VALUE",
                           help="CEPCI, payback, column_f_factor, ...")
    p = commands.add_parser("optimize", help="optimize as described in a JSON file")
    p.add_argument("config")
    p.add_argument("--out", required=True, help="new folder for the results")
    p.set_defaults(do=optimize)

    args = parser.parse_args(argv)
    logging.getLogger("idaes").setLevel(logging.WARNING)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            out, code = args.do(args)
    except ImportError as err:
        out, code = {"error": f"{err}. Install with: pip install idaes-pse && "
                              "idaes get-extensions"}, 2
    except Exception as err:
        out, code = {"error": f"{type(err).__name__}: {err}"}, 2
    json.dump(out, sys.stdout, indent=2, default=str)
    print()
    return code


if __name__ == "__main__":
    sys.exit(main())

"""One flowsheet description for both IDAES and Aspen Plus: the case file.

A case is a JSON file (or dict) that uses the words of Aspen Plus. Idaes_case.py builds it
in IDAES and Aspen_case.py writes it for Aspen Plus. This module only checks it, so it needs
neither program.

Units are fixed: degC, bar, kmol/hr, kW, m2, m3, m, kW/m2/K for U, kJ/mol for ACT-ENERGY.
"""
import copy
import json
import re


class CaseError(Exception):
    """The case cannot be used. The message lists every problem found."""


class Kind:
    """What a block type accepts.

    ins, outs (List): Port names. None means any number of streams, given as a list
    needs (List): Inputs that must be given
    optional (Dict): Other inputs with their defaults
    pick (List): (how many, [inputs]) groups: exactly so many of the inputs must be given
    """
    def __init__(self, text, ins, outs, needs=(), optional=None, pick=()):
        self.text, self.ins, self.outs = text, ins, outs
        self.needs, self.optional, self.pick = list(needs), dict(optional or {}), list(pick)

    def names(self):
        return self.needs + list(self.optional) + [n for _, group in self.pick for n in group]


COLUMN_SPECS = ["MOLE-RR", "MOLE-D", "MOLE-B", "D:F", "MOLE-BR", "Q1", "QN",
                "MOLE-FRAC-D", "MOLE-FRAC-B", "RECOV-D"]
THERMAL = (1, ["TEMP", "DUTY", "VFRAC"])

BLOCKS = {
    "RADFRAC": Kind(
        "Tray column. Stage 1 is the condenser and stage NSTAGE the reboiler", ["F"], ["D", "B"],
        ["NSTAGE", "FEED-STAGE", "PRES1"], {"CONDENSER": "TOTAL", "DP-STAGE": 0.0},
        [(2, COLUMN_SPECS)]),
    "FLASH2": Kind("Vapour-liquid flash vessel", ["F"], ["V", "L"], [], {"DP": 0.0, "PRES": None},
                   [THERMAL]),
    "HEATER": Kind("Heater or cooler with a utility", ["F"], ["P"], [],
                   {"DP": 0.0, "PRES": None, "PHASE": "VL"}, [THERMAL]),
    "HEATX": Kind("Counter-current exchanger between two streams", ["HOT", "COLD"],
                  ["HOT", "COLD"], ["U"],
                  {"FT": 1.0, "DP-HOT": 0.0, "DP-COLD": 0.0, "PHASE-HOT": "VL", "PHASE-COLD": "VL"},
                  [(1, ["AREA", "DUTY", "T-HOT", "T-COLD"])]),
    "MIXER": Kind("Mixes streams", None, ["P"], [], {"PRES": None}),
    "FSPLIT": Kind("Splits a stream into streams of the same composition", ["F"], None, ["FRAC"]),
    "PUMP": Kind("Liquid pump", ["F"], ["P"], ["PRES"], {"EFF": 0.75}),
    "RSTOIC": Kind("Reactor with given conversions", ["F"], ["P"], ["REACTIONS", "PHASE"],
                   {"DP": 0.0, "PRES": None}, [(1, ["TEMP", "DUTY"])]),
    "RCSTR": Kind("Stirred tank with kinetics", ["F"], ["P"], ["REACTIONS", "PHASE", "VOL"],
                  {"DP": 0.0, "PRES": None}, [(1, ["TEMP", "DUTY"])]),
    "RPLUG": Kind("Plug flow reactor with kinetics; TEMP gives a constant temperature, "
                  "ADIABATIC true no heat exchange", ["F"], ["P"],
                  ["REACTIONS", "PHASE", "LENGTH", "DIAM"], {}, [(1, ["TEMP", "ADIABATIC"])]),
}
NUMBERS = {"NSTAGE", "FEED-STAGE", "PRES1", "DP-STAGE", "MOLE-RR", "MOLE-D", "MOLE-B", "D:F",
           "MOLE-BR", "Q1", "QN", "TEMP", "DUTY", "VFRAC", "DP", "PRES", "U", "FT", "DP-HOT",
           "DP-COLD", "AREA", "T-HOT", "T-COLD", "EFF", "VOL", "LENGTH", "DIAM"}
POSITIVE = {"PRES1", "MOLE-RR", "MOLE-D", "MOLE-B", "D:F", "MOLE-BR", "PRES", "U", "FT", "AREA",
            "EFF", "VOL", "LENGTH", "DIAM"}
CHOICES = {"CONDENSER": ("TOTAL", "PARTIAL-V"), "PHASE": ("V", "L"), "PHASE-HOT": ("VL", "V", "L"),
           "PHASE-COLD": ("VL", "V", "L"), "ADIABATIC": (True,)}
STREAM_KEYS = {"TEMP", "VFRAC", "PRES", "MOLE-FLOW", "MOLE-FRAC"}
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,7}")


def is_number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and abs(x) < float("inf")


def read(source):
    """A case from a file name or a dict, checked and with all defaults filled in."""
    if isinstance(source, dict):
        case = copy.deepcopy(source)
    else:
        with open(source) as f:
            case = json.load(f)
    return check(case)


def change(case, changes):
    """Copy of a case with inputs replaced, such as {"T1.NSTAGE": 14, "F.TEMP": 80} or
    {"T1.MOLE-FRAC-D.benzene": 0.99}. Only inputs that the case already gives can change."""
    case = copy.deepcopy(case)
    for path, new in changes.items():
        *way, key = path.split(".")
        place = {**case.get("STREAMS", {}), **case.get("REACTIONS", {}), **case.get("BLOCKS", {})}
        for step in way:
            place = place.get(step) if isinstance(place, dict) else None
        if not way or not isinstance(place, dict) or key not in place:
            raise CaseError(f"'{path}' is not an input that this case gives")
        whole = key in ("NSTAGE", "FEED-STAGE") and is_number(new)
        place[key] = int(round(new)) if whole else new
    return case


def ports(block):
    """[(port, stream)] entering and leaving a block."""
    kind, sides = BLOCKS[block["TYPE"]], []
    for names, given in ((kind.ins, block["IN"]), (kind.outs, block["OUT"])):
        if names is None:
            sides.append([(stream, stream) for stream in given])
        elif isinstance(given, str):
            sides.append([(names[0], given)])
        else:
            sides.append([(n, given[n]) for n in names])
    return sides


def _check_ports(name, block, say):
    kind = BLOCKS[block["TYPE"]]
    for key, names in (("IN", kind.ins), ("OUT", kind.outs)):
        given = block.get(key)
        if names is None:
            good = isinstance(given, list) and len(given) > 1
            wanted = "a list of two or more streams"
        elif len(names) == 1:
            good, wanted = isinstance(given, str), "one stream name"
        else:
            good = isinstance(given, dict) and set(given) == set(names)
            wanted = "{" + ", ".join(f'"{n}": stream' for n in names) + "}"
        if not good:
            say(f"block {name}: {key} must be {wanted}")
            return False
    return True


def _check_fractions(where, fractions, components, say):
    if not isinstance(fractions, dict) or not all(is_number(x) for x in fractions.values()):
        return say(f"{where}: MOLE-FRAC must be {{component: number}}")
    unknown = set(fractions) - set(components)
    if unknown:
        say(f"{where}: {sorted(unknown)} not in COMPONENTS")
    if any(x < 0 for x in fractions.values()):
        say(f"{where}: a mole fraction is negative")
    if abs(sum(fractions.values()) - 1) > 1e-6:
        say(f"{where}: MOLE-FRAC adds up to {sum(fractions.values()):g}, not 1")


def _check_column(name, b, components, say):
    n, feed = b.get("NSTAGE"), b.get("FEED-STAGE")
    if not (isinstance(n, int) and isinstance(feed, int)):
        return say(f"block {name}: NSTAGE and FEED-STAGE must be whole numbers")
    if n < 5 or not 3 <= feed <= n - 2:
        say(f"block {name}: IDAES needs a tray above and below the feed, so NSTAGE >= 5 and "
            f"3 <= FEED-STAGE <= NSTAGE-2")
    for key in ("MOLE-FRAC-D", "MOLE-FRAC-B", "RECOV-D"):
        if key in b and not (isinstance(b[key], dict) and len(b[key]) == 1
                             and set(b[key]) <= set(components)
                             and all(is_number(x) and 0 < x < 1 for x in b[key].values())):
            say(f"block {name}: {key} must be {{one component: number between 0 and 1}}")
    if "D:F" in b and is_number(b["D:F"]) and b["D:F"] >= 1:
        say(f"block {name}: D:F must be below 1")
    given = {k for k in COLUMN_SPECS if k in b}
    if given <= {"MOLE-D", "MOLE-B", "D:F"} and len(given) == 2:
        say(f"block {name}: {sorted(given)} say the same thing twice; give a reflux ratio, "
            "boilup, duty or purity as the second")


def _check_reactions(name, b, case, say):
    defined, kinetic = case["REACTIONS"], b["TYPE"] != "RSTOIC"
    used = b.get("REACTIONS")
    names = used if isinstance(used, list) else list(used) if isinstance(used, dict) else []
    if not names or isinstance(used, list) != kinetic:
        return say(f"block {name}: REACTIONS must be " + (
            "a list of reaction names" if kinetic else
            '{reaction: {"CONV": number, "KEY": component}}'))
    for r in names:
        if r not in defined:
            say(f"block {name}: reaction {r} is not in REACTIONS")
            continue
        if kinetic and not {"PRE-EXP", "ACT-ENERGY", "EXP"} <= set(defined[r]):
            say(f"reaction {r}: {b['TYPE']} needs PRE-EXP, ACT-ENERGY and EXP")
        if not kinetic:
            conv = used[r]
            if not (isinstance(conv, dict) and set(conv) == {"CONV", "KEY"}
                    and is_number(conv["CONV"]) and 0 <= conv["CONV"] <= 1
                    and defined[r].get("STOIC", {}).get(conv["KEY"], 0) < 0):
                say(f"block {name}: reaction {r} needs CONV between 0 and 1 and a reactant as KEY")


def check(case):
    """Fill in the defaults and check a case. Raises CaseError with all problems at once."""
    problems = []
    say = problems.append
    if not isinstance(case, dict):
        raise CaseError("a case must be a JSON object")
    unknown = set(case) - {"TITLE", "COMPONENTS", "PROPERTIES", "STREAMS", "REACTIONS", "BLOCKS",
                           "ASPEN-ID"}
    if unknown:
        say(f"unknown sections {sorted(unknown)}")
    components = case.get("COMPONENTS")
    if not isinstance(components, list) or not components or not all(
            isinstance(c, str) for c in components):
        raise CaseError("COMPONENTS must be a list of names, such as [\"benzene\", \"toluene\"]")
    if len({c.lower() for c in components}) < len(components):
        say("a component is listed twice")
    case.setdefault("TITLE", "")
    case.setdefault("PROPERTIES", "IDEAL")
    if case["PROPERTIES"] not in ("IDEAL", "PENG-ROB"):
        say(f"PROPERTIES must be IDEAL or PENG-ROB, not {case['PROPERTIES']}")
    case.setdefault("REACTIONS", {})
    for section in ("STREAMS", "BLOCKS", "REACTIONS"):
        if not isinstance(case.setdefault(section, {}), dict) or not all(
                isinstance(v, dict) for v in case[section].values()):
            raise CaseError(f"{section} must be {{name: {{...}}}}")
    if not case["BLOCKS"] or not case["STREAMS"]:
        say("a case needs at least one stream and one block")

    for name, s in case["STREAMS"].items():
        for key in sorted(set(s) - STREAM_KEYS):
            say(f"stream {name}: unknown input {key}; valid: {sorted(STREAM_KEYS)}")
        if ("TEMP" in s) == ("VFRAC" in s):
            say(f"stream {name}: give TEMP or VFRAC, one of the two")
        for key in ("TEMP", "VFRAC", "PRES", "MOLE-FLOW"):
            if key in s and not is_number(s[key]):
                say(f"stream {name}: {key} must be a number")
        for key in ("PRES", "MOLE-FLOW"):
            if key not in s or (is_number(s[key]) and s[key] <= 0):
                say(f"stream {name}: {key} must be given and above 0")
        if is_number(s.get("TEMP")) and s["TEMP"] <= -273.15:
            say(f"stream {name}: TEMP is below absolute zero")
        if is_number(s.get("VFRAC")) and not 0 <= s["VFRAC"] <= 1:
            say(f"stream {name}: VFRAC must be between 0 and 1")
        _check_fractions(f"stream {name}", s.get("MOLE-FRAC"), components, say)

    for name, r in case["REACTIONS"].items():
        for key in sorted(set(r) - {"STOIC", "PRE-EXP", "ACT-ENERGY", "EXP"}):
            say(f"reaction {name}: unknown input {key}")
        stoic = r.get("STOIC")
        if not isinstance(stoic, dict) or not all(is_number(x) for x in stoic.values()) or not (
                any(x < 0 for x in stoic.values()) and any(x > 0 for x in stoic.values())):
            say(f"reaction {name}: STOIC must be {{component: coefficient}}, reactants negative")
        for key in ("STOIC", "EXP"):
            if isinstance(r.get(key), dict) and set(r[key]) - set(components):
                say(f"reaction {name}: {sorted(set(r[key]) - set(components))} not in COMPONENTS")
        if "EXP" in r and not (isinstance(r["EXP"], dict)
                               and any(r["EXP"].values())
                               and all(is_number(x) for x in r["EXP"].values())):
            say(f"reaction {name}: EXP must be {{component: order}}, with one order not 0")
        if "PRE-EXP" in r and not (is_number(r["PRE-EXP"]) and r["PRE-EXP"] > 0):
            say(f"reaction {name}: PRE-EXP must be a number above 0")
        if "ACT-ENERGY" in r and not is_number(r["ACT-ENERGY"]):
            say(f"reaction {name}: ACT-ENERGY must be a number")

    makers, users = {}, {}
    for name, b in case["BLOCKS"].items():
        if b.get("TYPE") not in BLOCKS:
            say(f"block {name}: TYPE must be one of {sorted(BLOCKS)}, not {b.get('TYPE')}")
            continue
        kind = BLOCKS[b["TYPE"]]
        if _check_ports(name, b, say):
            ins, outs = ports(b)
            for _, stream in ins:
                users.setdefault(stream, []).append(name)
            for _, stream in outs:
                makers.setdefault(stream, []).append(name)
        for key in sorted(set(b) - set(kind.names()) - {"TYPE", "IN", "OUT"}):
            say(f"block {name}: {b['TYPE']} has no input {key}; valid: {sorted(kind.names())}")
        for key in kind.needs:
            if key not in b:
                say(f"block {name}: {key} is missing")
        for count, group in kind.pick:
            given = [k for k in group if k in b]
            if len(given) != count:
                say(f"block {name}: give exactly {count} of {group}; {given or 'none'} given")
        if b.get("PRES") is not None and b.get("DP"):
            say(f"block {name}: give PRES or DP, not both")
        for key, default in kind.optional.items():
            b.setdefault(key, default)
        for key in sorted(NUMBERS & set(b)):
            if b[key] is None and key in kind.optional:
                continue
            if not is_number(b[key]):
                say(f"block {name}: {key} must be a number")
            elif key in POSITIVE and b[key] <= 0:
                say(f"block {name}: {key} must be above 0")
        if is_number(b.get("VFRAC")) and not 0 <= b["VFRAC"] <= 1:
            say(f"block {name}: VFRAC must be between 0 and 1")
        for key, valid in CHOICES.items():
            valid = ("VL", "V", "L") if (b["TYPE"], key) == ("HEATER", "PHASE") else valid
            if key in b and b[key] not in valid:
                say(f"block {name}: {key} must be one of {valid}")
        if b["TYPE"] == "RADFRAC":
            _check_column(name, b, components, say)
        elif b["TYPE"] in ("RSTOIC", "RCSTR", "RPLUG"):
            _check_reactions(name, b, case, say)
        elif b["TYPE"] == "FSPLIT" and isinstance(b["OUT"], list):
            f = b.get("FRAC")
            if not (isinstance(f, dict) and set(f) < set(b["OUT"]) and len(f) == len(b["OUT"]) - 1
                    and all(is_number(x) and 0 <= x <= 1 for x in f.values())
                    and sum(f.values()) <= 1):
                say(f"block {name}: FRAC must give a fraction for every outlet except one")

    for name in list(case["STREAMS"]) + list(case["BLOCKS"]):
        if not NAME.fullmatch(name):
            say(f"'{name}': names need a letter first, then letters, digits or _, 8 at most")
    for name in set(case["BLOCKS"]) & (set(case["STREAMS"]) | set(makers)):
        say(f"'{name}' is both a stream and a block")
    for table, what in ((makers, "leaves"), (users, "enters")):
        for stream, blocks in table.items():
            if len(blocks) > 1:
                say(f"stream {stream} {what} several blocks: {blocks}")
    for stream in users:
        if stream not in makers and stream not in case["STREAMS"]:
            say(f"stream {stream} enters {users[stream][0]} but no block makes it and it is not "
                "in STREAMS")
    for stream in case["STREAMS"]:
        if stream not in users:
            say(f"stream {stream} does not enter any block")
    if problems:
        raise CaseError("\n".join(problems))
    order(case)
    return case


def order(case):
    """Blocks in calculation order. A recycle needs a first guess of one stream in STREAMS."""
    known = set(case["STREAMS"])
    waiting, result = dict(case["BLOCKS"]), []
    while waiting:
        ready = [n for n, b in waiting.items() if all(s in known for _, s in ports(b)[0])]
        if not ready:
            loop = sorted({s for b in waiting.values() for _, s in ports(b)[0]} - known)
            raise CaseError(f"there is a recycle; add a first guess for one of the streams {loop} "
                            "to STREAMS")
        for n in ready:
            known |= {s for _, s in ports(waiting.pop(n))[1]}
            result.append(n)
    return result


def tears(case):
    """Streams that are in STREAMS as a first guess only, because a block makes them."""
    made = {s for b in case["BLOCKS"].values() for _, s in ports(b)[1]}
    return [s for s in case["STREAMS"] if s in made]

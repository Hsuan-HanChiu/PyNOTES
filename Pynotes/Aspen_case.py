"""The Aspen Plus side of a case file: write the input file (.inp), run it, compare with IDAES.

NOT TESTED WITH ASPEN PLUS. The input language was written from the Aspen Plus manuals and
published files; no computer with Aspen Plus was available. The tests check the text and, with
a stand-in for the Aspen object, the order of the steps. Try write() on a small case first: Aspen
Plus names the line of an input file that it does not accept.
"""
import os
import re

from . import Case
from . import Units as units
from .Units import ReadError

# version: (number of the COM object, databanks)
VERSIONS = {"V10": ("36.0", "APV100 PURE36"), "V11": ("37.0", "APV110 PURE37"),
            "V12": ("38.0", "APV120 PURE38"), "V14": ("40.0", "APV140 PURE40")}
# Aspen Plus names its components by an alias of the databank. "ASPEN-ID" of a case adds more.
ALIAS = {
    "hydrogen": "H2", "nitrogen": "N2", "oxygen": "O2", "argon": "AR", "carbon monoxide": "CO",
    "carbon dioxide": "CO2", "water": "H2O", "ammonia": "H3N", "methane": "CH4", "ethane": "C2H6",
    "propane": "C3H8", "n-butane": "C4H10-1", "butane": "C4H10-1", "isobutane": "C4H10-2",
    "n-pentane": "C5H12-1", "pentane": "C5H12-1", "n-hexane": "C6H14-1", "hexane": "C6H14-1",
    "n-heptane": "C7H16-1", "heptane": "C7H16-1", "cyclohexane": "C6H12-1", "ethylene": "C2H4",
    "propylene": "C3H6-2", "benzene": "C6H6", "toluene": "C7H8", "o-xylene": "C8H10-1",
    "m-xylene": "C8H10-2", "p-xylene": "C8H10-3", "ethylbenzene": "C8H10-4", "styrene": "C8H8",
    "methanol": "CH4O", "ethanol": "C2H6O-2", "1-propanol": "C3H8O-1", "isopropanol": "C3H8O-2",
    "acetone": "C3H6O-1", "acetic acid": "C2H4O2-1",
}
IN_UNITS = ("IN-UNITS MET PRESSURE=bar TEMPERATURE=C PDROP=bar MOLE-FLOW='kmol/hr' "
            "ENTHALPY-FLO=kW POWER=kW HEAT-TRANS-C='kW/sqm-K' MOLE-ENTHALP='kJ/mol' VOLUME=cum "
            "AREA=sqm LENGTH=meter MOLE-CONC='kmol/cum'")


# -- writing ---------------------------------------------------------------------------
def _number(x):
    return str(x) if isinstance(x, int) else f"{x:.8g}"


def _wrap(line, width=76):
    """Lines of an input file must stay short; '&' at the end continues one."""
    out, indent = [], len(line) - len(line.lstrip())
    while len(line) > width:
        cut = line.rfind(" ", indent + 1, width - 2)
        if cut < 0:
            break
        out.append(line[:cut] + " &")
        line = " " * (indent + 4) + line[cut + 1:]
    return out + [line]


class _Writer:
    def __init__(self, case, start, version, attempt):
        self.case, self.start, self.attempt = case, start, attempt
        if version not in VERSIONS:
            raise Case.CaseError(f"version must be one of {sorted(VERSIONS)}, not {version}")
        self.bank = VERSIONS[version][1]
        self.lines, self.notes = [], []
        self.ids = self._component_ids()
        names = list(case["BLOCKS"]) + list(case["STREAMS"]) + [
            s for b in case["BLOCKS"].values() for _, s in Case.ports(b)[1]]
        clash = {a for a in names for b in names if a != b and a.upper() == b.upper()}
        if clash:
            raise Case.CaseError(f"Aspen Plus does not tell upper from lower case: {sorted(clash)}")

    def _component_ids(self):
        given, ids = self.case.get("ASPEN-ID") or {}, {}
        self.alias = {}
        for c in self.case["COMPONENTS"]:
            alias = given.get(c) or ALIAS.get(c.lower())
            if alias is None:
                raise Case.CaseError(f"the Aspen Plus alias of {c} is not known; add it to the case, "
                                     f'such as "ASPEN-ID": {{"{c}": "C2H6O-2"}}')
            short = re.sub(r"[^A-Z0-9]", "", c.upper())[:8]
            if not short[0].isalpha():
                short = ("C" + short)[:8]
            base, i = short, 2
            while short in ids.values():
                short, i = f"{base[:7]}{i}", i + 1
            ids[c], self.alias[c] = short, alias
        return ids

    def say(self, text):
        self.lines += _wrap(text)

    def pairs(self, numbers):
        return " / ".join(f"{self.ids[c]} {_number(x)}" for c, x in numbers.items())

    def write(self):
        case = self.case
        self.say(";Written by PyNOTES from a case file; not tested with Aspen Plus")
        if case["TITLE"]:
            self.say("TITLE '" + case["TITLE"].replace("'", " ")[:60] + "'")
        self.say(IN_UNITS)
        self.say("DEF-STREAMS CONVEN ALL")
        self.say(f"DATABANKS '{self.bank}'")
        self.say(f"PROP-SOURCES '{self.bank}'")
        self.say("COMPONENTS")
        rows = [f"    {self.ids[c]} {self.alias[c]}" for c in case["COMPONENTS"]]
        self.lines += [r + " /" for r in rows[:-1]] + rows[-1:]
        self.say("FLOWSHEET")
        for name, b in case["BLOCKS"].items():
            ins, outs = Case.ports(b)
            self.say(f"    BLOCK {name} IN={' '.join(s for _, s in ins)} "
                     f"OUT={' '.join(s for _, s in outs)}")
        self.say(f"PROPERTIES {case['PROPERTIES']}")
        if case["PROPERTIES"] == "PENG-ROB":
            self.notes.append("Aspen Plus uses the interaction parameters of its databank, IDAES here "
                              "uses zero, so small differences are expected")
        for name, s in case["STREAMS"].items():
            self.say(f"STREAM {name}")
            if self.start and name in Case.tears(case):   # the guess for a recycle
                s = {**self.start["STREAMS"][name]}
            state = f"TEMP={_number(s['TEMP'])}" if "TEMP" in s else f"VFRAC={_number(s['VFRAC'])}"
            self.say(f"    SUBSTREAM MIXED {state} PRES={_number(s['PRES'])} "
                     f"MOLE-FLOW={_number(s['MOLE-FLOW'])}")
            self.say("    MOLE-FRAC " + self.pairs(s["MOLE-FRAC"]))
        for name, b in case["BLOCKS"].items():
            self.say(f"BLOCK {name} {b['TYPE']}")
            getattr(self, b["TYPE"].lower())(name, b)
        self.kinetics()
        for stream in Case.tears(case):
            self.say("TEAR")
            self.say(f"    TEAR {stream}")
        self.say("STREAM-REPOR MOLEFLOW MOLEFRAC")
        return "\n".join(self.lines) + "\n"

    # Blocks. In Aspen Plus PRES of 0 or below is a pressure drop.
    @staticmethod
    def pressure(b):
        return f"PRES={_number(b['PRES'] if b['PRES'] else -b['DP'] or 0)}"

    @staticmethod
    def given(b, keys):
        return " ".join(f"{k}={_number(b[k])}" for k in keys if k in b)

    @staticmethod
    def phase(b, key="PHASE"):
        return "" if b[key] == "VL" else f" NPHASE=1 PHASE={b[key]}"

    def flash2(self, name, b):
        self.say(f"    PARAM {self.given(b, ('TEMP', 'VFRAC', 'DUTY'))} {self.pressure(b)}")

    def heater(self, name, b):
        self.say(f"    PARAM {self.given(b, ('TEMP', 'VFRAC', 'DUTY'))} {self.pressure(b)}"
                 + self.phase(b))

    def heatx(self, name, b):
        kind = "SIMULATION" if "AREA" in b else "DESIGN"
        factor = f" FC={_number(b['FT'])}" if b["FT"] != 1 else ""
        self.say(f"    PARAM {self.given(b, ('AREA', 'DUTY', 'T-HOT', 'T-COLD'))} CALC-TYPE={kind} "
                 f"PRES-HOT={_number(-b['DP-HOT'] or 0)} PRES-COLD={_number(-b['DP-COLD'] or 0)} "
                 f"U-OPTION=CONSTANT F-OPTION=CONSTANT{factor} CALC-METHOD=SHORTCUT")
        self.say(f"    FEEDS HOT={b['IN']['HOT']} COLD={b['IN']['COLD']}")
        self.say(f"    OUTLETS-HOT {b['OUT']['HOT']}")
        self.say(f"    OUTLETS-COLD {b['OUT']['COLD']}")
        self.say(f"    HEAT-TR-COEF U={_number(b['U'])}")

    def mixer(self, name, b):
        self.say(f"    PARAM PRES={_number(b['PRES'] or 0)}")

    def fsplit(self, name, b):
        self.say("    FRAC " + " / ".join(f"{s} {_number(x)}" for s, x in b["FRAC"].items()))

    def pump(self, name, b):
        self.say(f"    PARAM PRES={_number(b['PRES'])} EFF={_number(b['EFF'])}")

    def rstoic(self, name, b):
        self.say(f"    PARAM {self.given(b, ('TEMP', 'DUTY'))} {self.pressure(b)}" + self.phase(b))
        for i, (r, x) in enumerate(b["REACTIONS"].items(), 1):
            self.say(f"    STOIC {i} MIXED {self.pairs(self.case['REACTIONS'][r]['STOIC'])}")
            self.say(f"    CONV {i} MIXED {self.ids[x['KEY']]} {_number(x['CONV'])}")

    def rcstr(self, name, b):
        self.say(f"    PARAM VOL={_number(b['VOL'])} {self.given(b, ('TEMP', 'DUTY'))} "
                 f"{self.pressure(b)}" + self.phase(b))
        self.say(f"    REACTIONS RXN-IDS={self.reaction_set(name)}")

    def rplug(self, name, b):
        kind = "T-SPEC" if "TEMP" in b else "ADIABATIC"
        self.say(f"    PARAM TYPE={kind} LENGTH={_number(b['LENGTH'])} DIAM={_number(b['DIAM'])}"
                 + self.phase(b))
        if "TEMP" in b:
            self.say(f"    T-SPEC 0.0 {_number(b['TEMP'])}")
        self.say(f"    REACTIONS RXN-IDS={self.reaction_set(name)}")

    def reaction_set(self, name):
        kinetic = [n for n, b in self.case["BLOCKS"].items() if b["TYPE"] in ("RCSTR", "RPLUG")]
        return f"R-{kinetic.index(name) + 1}"

    def kinetics(self):
        """One set of reactions for each reactor, as the phase belongs to the set."""
        for name, b in self.case["BLOCKS"].items():
            if b["TYPE"] not in ("RCSTR", "RPLUG"):
                continue
            self.say(f"REACTIONS {self.reaction_set(name)} POWERLAW")
            chosen = [self.case["REACTIONS"][r] for r in b["REACTIONS"]]
            for i, r in enumerate(chosen, 1):
                self.say(f"    REAC-DATA {i} PHASE={b['PHASE']} CBASIS=MOLARITY")
            for i, r in enumerate(chosen, 1):
                self.say(f"    RATE-CON {i} PRE-EXP={_number(r['PRE-EXP'])} "
                         f"ACT-ENERGY={_number(r['ACT-ENERGY'])}")
            for i, r in enumerate(chosen, 1):
                self.say(f"    STOIC {i} MIXED {self.pairs(r['STOIC'])}")
            for i, r in enumerate(chosen, 1):
                self.say(f"    POWLAW-EXP {i} MIXED "
                         + self.pairs({c: n for c, n in r["EXP"].items() if n}))

    def radfrac(self, name, b):
        """Purities and recoveries become design specs (SPEC and VARY). Their start values and
        the temperature profile come from IDAES, so that RadFrac begins near the solution."""
        n, total = b["NSTAGE"], b["CONDENSER"] == "TOTAL"
        D, B = b["OUT"]["D"], b["OUT"]["B"]
        row = self.start["BLOCKS"][name] if self.start else {}
        param = f"    PARAM NSTAGE={n}"
        if self.attempt == 1:
            param += " MAXOL=100"
        elif self.attempt >= 2:
            param += " ALGORITHM=NEWTON MAXOL=200"
        self.say(param)
        self.say(f"    COL-CONFIG CONDENSER={b['CONDENSER']}")
        self.say(f"    FEEDS {b['IN']} {b['FEED-STAGE']} ON-STAGE")
        self.say(f"    PRODUCTS {D} 1 {'L' if total else 'V'} / {B} {n} L")
        self.say(f"    P-SPEC 1 {_number(b['PRES1'])}")
        operating = {k: b[k] for k in ("MOLE-RR", "MOLE-D", "MOLE-B", "D:F", "MOLE-BR", "Q1", "QN")
                     if k in b}
        wanted = [k for k in ("MOLE-FRAC-D", "MOLE-FRAC-B", "RECOV-D") if k in b]
        vary = []
        for k in ("MOLE-RR", "MOLE-D"):
            distillate = {"MOLE-D", "MOLE-B", "D:F"} & set(operating)
            if len(operating) < 2 and k not in operating and not (k == "MOLE-D" and distillate):
                if k not in row:
                    raise Case.CaseError(f"block {name}: purities need start values for {k}; write "
                                         "the file with the results of IDAES")
                operating[k] = row[k]
                vary.append(k)
        self.say(f"    COL-SPECS {' '.join(f'{k}={_number(x)}' for k, x in operating.items())}"
                 f"{'' if total else ' MOLE-RDV=1'} DP-COND={_number(b['DP-STAGE'])} "
                 f"DP-STAGE={_number(b['DP-STAGE'])}")
        if row:
            self.say("    T-EST " + " / ".join(f"{r['STAGE']} {r['TEMP']:.2f}"
                                               for r in row["PROFILE"]))
        if self.attempt >= 3 and wanted:
            self.notes.append(f"block {name}: {', '.join(wanted)} not used as specifications, the "
                              "reflux ratio and distillate of IDAES are fixed instead")
            return
        for i, k in enumerate(wanted, 1):
            (c, x), = b[k].items()
            stream = B if k == "MOLE-FRAC-B" else D
            what = f"MOLE-RECOV {_number(x)}" if k == "RECOV-D" else f"MOLE-FRAC {_number(x)}"
            base = f" BASE-STREAMS={b['IN']}" if k == "RECOV-D" else ""
            self.say(f"    SPEC {i} {what} COMPS={self.ids[c]} STREAMS={stream}{base}")
        F = self.start["STREAMS"][b["IN"]]["MOLE-FLOW"] if self.start else None
        for i, k in enumerate(vary[:len(wanted)], 1):
            x = row[k]
            high = 5 * x if k == "MOLE-RR" else min(1.3 * x, 0.5 * (x + F))
            self.say(f"    VARY {i} {k} {_number((0.2 if k == 'MOLE-RR' else 0.7) * x)} "
                     f"{_number(high)}")


def text(case, start=None, version="V14", attempt=0):
    """(input file, notes). start: results of IDAES for the case, from Design.summary.

    attempt 0 to 3 are the steps of verify(), from the usual RadFrac settings to a column with
    fixed reflux ratio and distillate.
    """
    writer = _Writer(Case.read(case), start, version, attempt)
    return writer.write(), writer.notes


def write(case, filename, start=None, version="V14", attempt=0):
    content, notes = text(case, start, version, attempt)
    with open(filename, "w", newline="\r\n") as f:
        f.write(content)
    return {"file": os.path.abspath(filename), "version": version, "notes": notes,
            "tested_with_aspen": False}


# -- running ---------------------------------------------------------------------------
def _open(filename, version):
    import win32com.client as win32

    aspen = win32.Dispatch(f"Apwn.Document.{VERSIONS[version][0]}")
    aspen.InitFromFile2(os.path.abspath(filename))
    aspen.SuppressDialogs = 1
    return aspen


def _problems(aspen, case):
    """Why a run cannot be used; empty if it converged."""
    found = []
    node = units.find(aspen, r"\Data\Results Summary\Run-Status\Output\PER_ERROR")
    if node is not None and node.value not in (None, 0):
        found.append("the run ended with errors")
    for name in case["BLOCKS"]:
        node = units.find(aspen, rf"\Data\Blocks\{name.upper()}\Output\BLKSTAT")
        if node is None or node.value is None:
            found.append(f"block {name} has no result")
        elif node.value == 1:   # 0 fine, 1 error, 2 warning
            found.append(f"block {name} did not converge")
    return found


def _read(aspen, case, ids):
    """Streams and duties, in the units of the case."""
    out = {"STREAMS": {}, "BLOCKS": {}}
    for b in case["BLOCKS"].values():
        for side in Case.ports(b):
            for _, s in side:
                path = rf"\Data\Streams\{s.upper()}\Output"
                fractions = {}
                for c in case["COMPONENTS"]:
                    node = units.find(aspen, rf"{path}\MOLEFRAC\MIXED\{ids[c]}")
                    fractions[c] = 0.0 if node is None or node.value is None else node.value
                out["STREAMS"][s] = {
                    "TEMP": units.read(aspen, path + r"\TEMP_OUT\MIXED", units.TEMPERATURE_C),
                    "PRES": units.read(aspen, path + r"\PRES_OUT\MIXED",
                                       units.PRESSURE_BARG) + units.ATM_BAR,
                    # The input file sets kmol/hr for the whole run
                    "MOLE-FLOW": units.read(aspen, path + r"\MOLEFLMX\MIXED"),
                    "MOLE-FRAC": fractions}
    for name, b in case["BLOCKS"].items():
        path = rf"\Data\Blocks\{name.upper()}\Output"
        nodes = {"Q1": "COND_DUTY", "QN": "REB_DUTY"} if b["TYPE"] == "RADFRAC" else (
            {"DUTY": "QCALC"} if b["TYPE"] in ("FLASH2", "HEATER", "RSTOIC", "RCSTR", "RPLUG")
            else {})
        row = {}
        for key, node in nodes.items():
            try:
                row[key] = units.read(aspen, rf"{path}\{node}", units.POWER_KW)
            except ReadError:
                pass   # compared where both programs have a number
        out["BLOCKS"][name] = row
    return out


def compare(idaes, aspen):
    """Rows of the values of both programs, the largest differences first. Temperatures and
    mole fractions are compared by difference, the others relative to IDAES."""
    rows = []

    def add(name, a, b, relative, limit):
        off = (b - a) / max(abs(a), 1e-6) if relative else b - a
        rows.append({"name": name, "IDAES": a, "Aspen": b, "difference": off,
                     "relative": relative, "ok": abs(off) <= limit})

    for s, there in aspen["STREAMS"].items():
        here = idaes["STREAMS"][s]
        add(f"{s}.TEMP", here["TEMP"], there["TEMP"], False, 2.0)
        add(f"{s}.PRES", here["PRES"], there["PRES"], True, 0.01)
        add(f"{s}.MOLE-FLOW", here["MOLE-FLOW"], there["MOLE-FLOW"], True, 0.03)
        for c, x in here["MOLE-FRAC"].items():
            add(f"{s}.MOLE-FRAC.{c}", x, there["MOLE-FRAC"][c], False, 0.01)
    for name, there in aspen["BLOCKS"].items():
        for key, number in there.items():
            here = idaes["BLOCKS"][name].get(key)
            if here is not None and max(abs(here), abs(number)) > 1:
                add(f"{name}.{key}", here, number, True, 0.05)
    return sorted(rows, key=lambda r: (r["ok"], -abs(r["difference"])))


def verify(case, folder, version="V14", start=None, opener=_open):
    """Take a case that IDAES has solved to Aspen Plus, until it converges there too.

    The attempts: the usual RadFrac settings; more iterations; the Newton algorithm; the
    reflux ratio and distillate of IDAES in place of purities.

    Args:
        folder (String): New folder for the input files and the Aspen Plus file
        start (Dict): Results of IDAES; solved here if not given
        opener: Function (file name, version) that returns the Aspen Plus object
    """
    case = Case.read(case)
    if start is None:
        from .Design import link, summary
        start = summary(link(case))
    if start["status"] != 0:
        return {"converged": False, "message": f"IDAES did not converge: {start['message']}"}
    if os.path.isdir(folder) and os.listdir(folder):
        raise FileExistsError(f"Results folder is not empty: {os.path.abspath(folder)}")
    os.makedirs(folder, exist_ok=True)
    column = any(b["TYPE"] == "RADFRAC" for b in case["BLOCKS"].values())
    tries = []
    for attempt in range(4 if column else 1):
        name = os.path.join(folder, f"attempt{attempt + 1}")
        written = write(case, name + ".inp", start, version, attempt)
        aspen = opener(name + ".inp", version)
        try:
            aspen.Engine.Run2()
            problems = _problems(aspen, case)
            tries.append({"file": written["file"], "problems": problems})
            if not problems:
                aspen.SaveAs(os.path.abspath(name + ".apw"))
                there = _read(aspen, case, _Writer(case, start, version, 0).ids)
                rows = compare(start, there)
                return {"converged": True, "attempts": tries, "notes": written["notes"],
                        "aspen_file": os.path.abspath(name + ".apw"),
                        "agrees": all(r["ok"] for r in rows), "comparison": rows}
        finally:
            aspen.Close()
    return {"converged": False, "attempts": tries,
            "message": "Aspen Plus did not converge; open the last .inp file and read its messages"}

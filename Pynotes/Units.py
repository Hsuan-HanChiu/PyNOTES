"""Units of PyNOTES, for Aspen Plus and IDAES.

Every value is read from the simulator in the units below, which are the units that
Economics.py asks for. The unit set of the Aspen Plus file, or the units of the variables
of an IDAES model, then make no difference.

    temperature degC, pressure barg, duty and power kW, length m, area m2,
    volume m3, volume flow m3/s, money kUSD and kUSD/year

Units.read reads from Aspen Plus, Idaes_commander.to_units from IDAES; both take the
constants below. This is the only file that knows how Aspen Plus numbers its units.
"""

ATM_BAR = 1.01325     # 0 barg
ZERO_C_K = 273.15     # 0 degC


class Unit(tuple):
    """(row, column) of the Aspen Plus unit table, for ValueForUnit; .name is for IDAES."""
    def __new__(cls, row, column, name):
        unit = super().__new__(cls, (row, column))
        unit.name = name
        return unit


AREA_M2 = Unit(1, 1, "m^2")
VOLUME_FLOW_M3_S = Unit(12, 1, "m^3/s")
POWER_KW = Unit(13, 14, "kW")
LENGTH_M = Unit(17, 1, "m")
PRESSURE_BARG = Unit(20, 15, "barg")
TEMPERATURE_C = Unit(22, 4, "degC")
VOLUME_M3 = Unit(27, 1, "m^3")


class ReadError(Exception):
    """A value that the calculation needs is not in the Aspen Plus file."""


def find(aspen, path):
    """The node at this path, or None."""
    return aspen.Application.Tree.FindNode(path)


def read(aspen, path, unit=None):
    """Value of a node in one of the units above; without a unit, as it stands.

    Raises:
        ReadError: The node is missing or empty. The message contains its path.
    """
    node = find(aspen, path)
    if node is None:
        raise ReadError(f"{path} does not exist")
    value = node.value if unit is None else node.ValueForUnit(*unit)
    if value is None:
        raise ReadError(f"{path} has no value; did Aspen Plus run and converge?")
    return value


# The same value in a second unit, and how the two are related
_CHECKS = {
    "temperature": (TEMPERATURE_C, "degC", (22, 1), "K", lambda C: C + ZERO_C_K),
    "pressure": (PRESSURE_BARG, "barg", (20, 1), "Pa", lambda barg: (barg + ATM_BAR) * 1e5),
    "volume flow": (VOLUME_FLOW_M3_S, "m3/s", (12, 7), "m3/h", lambda flow: flow * 3600),
    "duty": (POWER_KW, "kW", (13, 1), "W", lambda kW: kW * 1000),
}


def check_units(aspen):
    """Compare the unit numbers above with a second unit, on the values of an open file.

    Prints a line for each value and returns True if all of them agree. Run it once for
    each Aspen Plus version: the numbers come from published code, not from a manual.
    """
    def names(path):
        node = find(aspen, path)
        return [] if node is None else [item.name for item in node.Elements]

    paths = []
    for stream in names(r"\Data\Streams"):
        output = rf"\Data\Streams\{stream}\Output"
        paths += [("temperature", output + r"\TEMP_OUT\MIXED"),
                  ("pressure", output + r"\PRES_OUT\MIXED"),
                  ("volume flow", output + r"\VOLFLMX\MIXED")]
    for block in names(r"\Data\Blocks"):
        paths.append(("duty", rf"\Data\Blocks\{block}\Output\QCALC"))

    seen, good = set(), True
    for quantity, path in paths:
        unit, label, other_unit, other_label, convert = _CHECKS[quantity]
        try:
            value, other = read(aspen, path, unit), read(aspen, path, other_unit)
        except ReadError:
            continue
        seen.add(quantity)
        agrees = abs(convert(value) - other) <= 1e-4 * max(abs(other), 1e-6)
        good = good and agrees
        print(f"{'ok   ' if agrees else 'WRONG'} {quantity}: {value:g} {label} = "
              f"{other:g} {other_label}   {path}")
    for quantity in set(_CHECKS) - seen:
        print(f"      {quantity}: no value found, not checked")
    return good and seen == set(_CHECKS)

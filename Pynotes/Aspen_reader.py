"""Turn an Aspen Plus file into a list of equipment, in the units of Units.py.

This is the step between the simulator and the economic model: it reads and sizes, and
knows no prices. Aspen_commander.TAC_cal prices the list with Economics.py.
"""
import math
try:
    from . import Get_variable as apvar
    from . import Units as units
except ImportError: # Run from inside the Pynotes folder
    import Get_variable as apvar
    import Units as units

FREE = ('MIXER', 'FSPLIT', 'VALVE', 'MULT', 'DUPL')  # cost nothing by themselves
REACTORS = {'RCSTR': 'CSTR', 'RPLUG': 'PFR', 'RBATCH': 'BATCH'}
FLASH_RESIDENCE_MIN = 5
DEFAULT_DIAMETER_M = 0.68

# Block attributes of Aspen Plus: the type, and the status with its bit for "deactivated"
_TYPE, _STATUS, _DISABLED = 6, 12, 4096

# Overall coefficients in kW/m2/K for an exchanger between two process streams, by what
# each side does. Economics.py has only those against utilities.
# From Aspen Calculator V9.6; its author marked the two with * as uncertain.
U_PROCESS = {
    frozenset(['liquid']): 0.57,
    frozenset(['gas']): 0.17,
    frozenset(['gas', 'liquid']): 0.57,             # *
    frozenset(['gas', 'phase change']): 0.28,
    frozenset(['liquid', 'phase change']): 0.85,
    frozenset(['phase change']): 0.57,              # *
}


class Equipment:
    """One piece of equipment to price.

    name (String): Block name; both names for two blocks that are one exchanger
    block_type (String): Aspen Plus block type in capitals
    kind (String): column, vessel, utility exchanger, exchanger, reactor, compressor, pump
    size (Dict): What Economics.py needs, each name with its unit
    notes (List): Assumptions made here
    """
    def __init__(self, name, block_type, kind, size, notes=()):
        self.name, self.block_type, self.kind = name, block_type, kind
        self.size, self.notes = size, list(notes)

    def __repr__(self):
        return f"Equipment({self.name!r}, {self.kind!r}, {self.size})"


def _column(name, aspen):
    D, notes = apvar.getvar_diameter(name, aspen), []
    if D is None:
        D = DEFAULT_DIAMETER_M
        notes.append(f"no column diameter in the file, {D} m is used. "
                     "Set the column internals")
    _, NT, Tt, Tb, Qc, Qr, P = apvar.getvar_column(D, name, aspen)
    return [Equipment(name, 'RADFRAC', 'column', {
        'diameter_m': D, 'trays': NT, 'Ttop_C': Tt, 'Tbottom_C': Tb,
        'condenser_kW': Qc, 'reboiler_kW': Qr, 'pressure_barg': P}, notes)]


def _utility(name, block_type, Ti, To, Q, P):
    """Heater or cooler with a utility. No equipment without duty."""
    if abs(Q) <= 0.001:
        return []
    if Ti == To: # The mean temperature difference is 0/0 at equal temperatures
        Ti, To = (To - 0.01, To) if Q > 0 else (To + 0.01, To)
    return [Equipment(name, block_type, 'utility exchanger', {
        'Tin_C': Ti, 'Tout_C': To, 'duty_kW': Q, 'pressure_barg': P})]


def _flash(name, aspen):
    V, D, P, n = apvar.getvar_flash(name, FLASH_RESIDENCE_MIN, aspen)
    vessel = Equipment(name, 'FLASH2', 'vessel', {
        'volume_m3': V, 'diameter_m': D, 'pressure_barg': P, 'count': n})
    # The vessel has no duty in eco.flash, so a heater or cooler is added for it
    Ti, To, Q, P = apvar.getvar_exchanger(name, aspen)
    low, high = min(Ti, To), max(Ti, To)
    if high - low < 0.01:
        high = low + 0.01
    if Q > 0:
        return [vessel] + _utility(name, 'FLASH2', low, high, Q, P)
    return [vessel] + _utility(name, 'FLASH2', high, low, Q, P)


def _reactor(name, block_type, r_time, liq_hold, aspen):
    V, D, Ti, To, P, Q, n = apvar.getvar_reactor(name, r_time, liq_hold, aspen)
    if block_type == 'RPLUG':
        n = 1 # V is already the volume of all tubes together, so it is one vessel
    return [Equipment(name, block_type, 'reactor', {
        'type': REACTORS[block_type], 'volume_m3': V, 'diameter_m': D, 'Tin_C': Ti,
        'Tout_C': To, 'pressure_barg': P, 'duty_kW': Q, 'count': n})]


# -- heat streams between two Heater blocks -----------------------------------
def _heat_streams(name, aspen):
    """Names of the heat streams at a block."""
    node = units.find(aspen, rf'\Data\Blocks\{name}\Connections')
    if node is None:
        return []
    return [e.name for e in node.Elements if str(e.value).startswith('HS')]


def _phase(name, aspen):
    """What the process stream through a Heater does: liquid, gas or phase change."""
    sheet = r'\Data\Flowsheet\Section\GLOBAL\Input'
    fractions = [
        units.read(aspen, rf'\Data\Streams\{stream}\Output\VFRAC_OUT\MIXED')
        for stream in (units.read(aspen, rf'{sheet}\{end}\{name}\#0')
                       for end in ('INSTRM', 'OUTSTRM'))]
    if fractions == [0, 0]:
        return 'liquid'
    return 'gas' if fractions == [1, 1] else 'phase change'


def _process_exchanger(first, second, data, aspen):
    """One exchanger for two Heater blocks, the first giving its duty to the second."""
    (hot_in, hot_out, Q, P1), (cold_in, cold_out, _, P2) = data[first], data[second]
    U = U_PROCESS[frozenset([_phase(first, aspen), _phase(second, aspen)])]
    a, b = hot_in - cold_out, hot_out - cold_in # Counter-current
    area = None # Temperature cross
    if min(a, b) > 0:
        lmtd = a if math.isclose(a, b, rel_tol=1e-6) else (a - b) / math.log(a / b)
        area = abs(Q) / U / lmtd
    return Equipment(f'{first}+{second}', 'HEATER', 'exchanger', {
        'area_m2': area, 'pressure_barg': max(P1, P2)},
        [f"one heat exchanger, joined by a heat stream, U = {U} kW/m2/K"])


def _heaters(names, aspen):
    data = {}
    for name in names:
        try:
            data[name] = apvar.getvar_exchanger(name, aspen)
        except units.ReadError as err:
            raise units.ReadError(f"block '{name}': {err}") from None
    streams = {name: _heat_streams(name, aspen) for name in names}
    result, done = [], set()
    for name in names:
        if name in done:
            continue
        Ti, To, Q, P = data[name]
        notes = []
        if streams[name] and abs(Q) > 0.001:
            partners = [n for n in names if n != name and set(streams[n]) & set(streams[name])]
            if (len(partners) == 1 and len(streams[name]) == len(streams[partners[0]]) == 1
                    and math.isclose(Q, -data[partners[0]][2], rel_tol=0.01)):
                pair = (name, partners[0]) if Q < 0 else (partners[0], name)
                result.append(_process_exchanger(*pair, data, aspen))
                done.update(pair)
                continue
            notes = ["its heat stream does not join it to exactly one Heater with the "
                     "same duty, so the whole duty is priced with a utility"]
        items = _utility(name, 'HEATER', Ti, To, Q, P)
        for item in items:
            item.notes += notes
        result += items
    return result


def read_equipment(aspen, batch=None):
    """
    Args:
        aspen (String): Your Aspen Plus file, after a run
        batch (Dict): {block name: (r_time, liq_hold)} for each RBatch block

    Returns:
        List: [List of Equipment, {block name: why it is not in that list}]

    Raises:
        Units.ReadError: A value is missing. The message names the block and the path
    """
    equipment, left_out, heaters = [], {}, []
    for block in units.find(aspen, r'\Data\Blocks').Elements:
        name, block_type = block.name, str(block.AttributeValue(_TYPE)).upper()
        if block_type in FREE:
            continue
        if (block.AttributeValue(_STATUS) or 0) & _DISABLED:
            left_out[name] = "it is deactivated"
            continue
        try:
            if block_type == 'RADFRAC':
                equipment += _column(name, aspen)
            elif block_type == 'FLASH2':
                equipment += _flash(name, aspen)
            elif block_type == 'HEATER':
                heaters.append(name) # Two of them can be one exchanger
            elif block_type == 'RBATCH' and name not in (batch or {}):
                left_out[name] = ("give its residence time and liquid holdup, "
                                  "TAC_cal(aspen, batch={name: (r_time, liq_hold)})")
            elif block_type in REACTORS:
                r_time, liq_hold = (batch or {}).get(name, (None, None))
                equipment += _reactor(name, block_type, r_time, liq_hold, aspen)
            elif block_type == 'HEATX':
                A, P, _ = apvar.getvar_heatx(name, aspen)
                equipment.append(Equipment(name, block_type, 'exchanger', {
                    'area_m2': A, 'pressure_barg': P}))
            elif block_type == 'COMPR':
                equipment.append(Equipment(name, block_type, 'compressor', {
                    'work_kW': apvar.getvar_compressor(name, aspen)}))
            elif block_type == 'PUMP':
                W, P = apvar.getvar_pump(name, aspen)
                equipment.append(Equipment(name, block_type, 'pump', {
                    'work_kW': W, 'pressure_barg': P}))
            else:
                left_out[name] = f"no cost correlation for {block.AttributeValue(_TYPE)}"
        except units.ReadError as err:
            raise units.ReadError(f"block '{name}': {err}") from None
    equipment += _heaters(heaters, aspen)
    return equipment, left_out

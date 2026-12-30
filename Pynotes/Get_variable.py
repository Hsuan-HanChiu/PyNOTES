"""Read the sizes that Economics.py needs from an Aspen Plus file, in the units of Units.py.

A value that is missing raises Units.ReadError with its path.
"""
import numpy as np
import logging
try:
    from . import Units as units
except ImportError: # Run from inside the Pynotes folder
    import Units as units

logging.basicConfig(level=logging.ERROR, format='%(asctime)s - %(levelname)s - %(message)s')

def getvar_reactor(bname, r_time, liq_hold, aspen):
    """
    Args:
        bname (String): Block name
        r_time (Float): Resident time, Batch only (hour)
        liq_hold (Float): Liquid holdup (cubic meter/sec == m3/s)
        aspen (String): Your Aspen Plus file direction

    Returns:
        List: [Volume, Diameter, Inlet temperature, Outlet temperature, Pressure, Duty, Number of tubes]
    """
    type = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\BLKTYPE\\{bname}").upper()

    if type == "RBATCH":
        iname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\INSTRM\\{bname}\\#0")
        oname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0")
        FV = units.read(aspen, f'\\Data\\Streams\\{oname}\\Output\\VOLFLMX\\MIXED', units.VOLUME_FLOW_M3_S)
        Ti = units.read(aspen, f'\\Data\\Streams\\{iname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
        To = units.read(aspen, f'\\Data\\Streams\\{oname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
        Q = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\QCALC', units.POWER_KW)
        P = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\B_PRES', units.PRESSURE_BARG)
        V = FV * 3600 * r_time / liq_hold 
        n = 1 
        M = V
        while M > 75:
            n += 1
            M = V / n
        V = M
        D = (V * 2 / np.pi) ** (1/3)

    elif type == "RPLUG":
        iname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\INSTRM\\{bname}\\#0")
        oname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0")
        L = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Input\\LENGTH', units.LENGTH_M)
        D = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Input\\DIAM', units.LENGTH_M)

        P = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\B_PRES\\MIXED\\1', units.PRESSURE_BARG)
        Ti = units.read(aspen, f'\\Data\\Streams\\{iname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
        To = units.read(aspen, f'\\Data\\Streams\\{oname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
        Q = round(units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\QCALC', units.POWER_KW), 0)  

        chk_ntube = units.find(aspen, f'\\Data\\Blocks\\{bname}\\Input\\CHK_NTUBE')
        if chk_ntube and chk_ntube.value == "NO":
            V = np.pi / 4 * D * D * L
            n = 1
        else:
            n = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Input\\NTUBE')
            V = np.pi / 4 * D * D * L * n * 2

    elif type == "RCSTR":
        iname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\INSTRM\\{bname}\\#0")
        oname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0")
        V = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\TOT_VOL', units.VOLUME_M3)
        Ti = units.read(aspen, f'\\Data\\Streams\\{iname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
        To = units.read(aspen, f'\\Data\\Streams\\{oname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
        Q = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\QCALC', units.POWER_KW)
        P = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\B_PRES', units.PRESSURE_BARG)
        n = 1 
        M = V
        while M > 35:
            n += 1
            M = V / n
        V = M
        D = (V * 2 / np.pi) ** (1/3)  

    else:
        raise units.ReadError(f"Unknown reactor type '{type}' for block '{bname}'")

    return [V, D, Ti, To, P, Q, n]


def _end_duty(name, duty, kind, aspen):
    """Duty of a condenser or reboiler in kW; 0 if the column has none."""
    path = f'\\Data\\Blocks\\{name}\\Output\\{duty}'
    kind_node = units.find(aspen, f'\\Data\\Blocks\\{name}\\Input\\{kind}')
    if units.find(aspen, path) is None or (kind_node is not None and kind_node.value == 'NONE'):
        return 0.0
    return units.read(aspen, path, units.POWER_KW)


def getvar_diameter(name, aspen):
    """
    Args:
        name (String): Block name of a RadFrac column
        aspen (String): Your Aspen Plus file

    Returns:
        Float: Diameter (meter) of the first section that has one: Column Internals
            INT-1/CS-1, then any other internals, then Tray Sizing. None if there is none.
    """
    def names(path):
        node = units.find(aspen, path)
        return [] if node is None else [item.name for item in node.Elements]

    block = f'\\Data\\Blocks\\{name}'
    internals = block + '\\Subobjects\\Column Internals'
    sections = [('INT-1', 'CS-1')]
    for i in names(internals):
        sections += [(i, s) for s in names(f'{internals}\\{i}\\Subobjects\\Sections')]
    paths = [f'{internals}\\{i}\\Subobjects\\Sections\\{s}\\Input\\CA_DIAM\\{i}\\{s}' for i, s in sections]
    sizing = block + '\\Subobjects\\Tray Sizing'
    paths += [f'{sizing}\\{n}\\Output\\DIAM4\\{n}' for n in names(sizing)]
    for path in paths:
        try:
            return units.read(aspen, path, units.LENGTH_M)
        except units.ReadError:
            continue
    return None


def getvar_column(D, name, aspen):
    """
    Args:
        D (Float): Column diameter (meter)
        name (String): Block name
        aspen (String): Your Aspen Plus file

    Returns:
        List: [Volume, Number of Trays, Top temperature, Bot temperature, Condenser duty, Reboiler duty, Pressure] 
    """
    NT = units.read(aspen, f'\\Data\\Blocks\\{name}\\Input\\NSTAGE')
    Tt = units.read(aspen, f'\\Data\\Blocks\\{name}\\Output\\TOP_TEMP', units.TEMPERATURE_C)
    Tb = units.read(aspen, f'\\Data\\Blocks\\{name}\\Output\\BOTTOM_TEMP', units.TEMPERATURE_C)
    Qc = _end_duty(name, 'COND_DUTY', 'CONDENSER', aspen)
    Qr = _end_duty(name, 'REB_DUTY', 'REBOILER', aspen)
    P = units.read(aspen, f'\\Data\\Blocks\\{name}\\Output\\B_PRES\\1', units.PRESSURE_BARG)
    V = np.pi / 4 * float(NT) * 0.6 * 1.2 * 1.2
    return [V, NT, Tt, Tb, Qc, Qr, P]


def getvar_flash(bname, r_time, aspen):
    """
    Args:
        bname (String): Block name
        r_time (Float): Resident time (minute)
        aspen (String): Your Aspen Plus file

    Returns:
        List: [Volume, Diameter, Pressure, Number of vessel]
    """
    oname_V = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0")
    oname_L = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#1")

    FV1 = units.read(aspen, f'\\Data\\Streams\\{oname_V}\\Output\\VOLFLMX\\MIXED', units.VOLUME_FLOW_M3_S)
    FV2 = units.read(aspen, f'\\Data\\Streams\\{oname_L}\\Output\\VOLFLMX\\MIXED', units.VOLUME_FLOW_M3_S)
    FV = min(FV1, FV2)
    P = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\B_PRES', units.PRESSURE_BARG)
    V = FV * 60 * r_time * 2
    n = 1
    M = V
    while M > 520:
        n += 1
        M = V / n
    V = M
    D = (V * 2 / np.pi) ** (1/3)
    return [V, D, P, n]


def getvar_decanter(bname, r_time, aspen):
    """
    Args:
        bname (String): Block name
        r_time (Float): Resident time (minute)
        aspen (String): Your Aspen Plus file

    Returns:
        List: [Volume, Diameter, Pressure, Number of vessel]
    """
    FV1 = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0", units.VOLUME_FLOW_M3_S)
    FV2 = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#1", units.VOLUME_FLOW_M3_S)
    P = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\B_PRES', units.PRESSURE_BARG)
    V = (FV1 + FV2) * 60 * r_time
    n = 1 
    M = V
    while M > 628:
        n += 1
        M = V / n
    V = M
    D = (V * 2 / np.pi) ** (1/3)
    return [V, D, P, n]


def getvar_exchanger(bname, aspen):
    """
    Args:
        bname (String): Block name
        aspen (String): Your Aspen Plus file

    Returns:
        List: [Inlet temperature, Outlet temperature, Duty, Pressure] 
    """
    iname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\INSTRM\\{bname}\\#0")
    oname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0")
    Ti = units.read(aspen, f'\\Data\\Streams\\{iname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
    To = units.read(aspen, f'\\Data\\Streams\\{oname}\\Output\\TEMP_OUT\\MIXED', units.TEMPERATURE_C)
    Q = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\QCALC', units.POWER_KW)
    P = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\B_PRES', units.PRESSURE_BARG)
    return [Ti, To, Q, P]


def getvar_heatx(bname, aspen):
    """
    Args:
        bname (String): Block name
        aspen (String): Your Aspen Plus file

    Returns:
        List: [Heat exchanger area, Pressure, Minimum temperature difference] 
    """
    A = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\HX_AREAP', units.AREA_M2)
    P1 = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\HOTINP', units.PRESSURE_BARG)
    P2 = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\COLDINP', units.PRESSURE_BARG)
    P3 = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\HOT_PRES', units.PRESSURE_BARG)
    P4 = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\COLD_PRES', units.PRESSURE_BARG)
    P = max([P1, P2, P3, P4])

    N = units.read(aspen, f"\\Data\\Blocks\\{bname}\\Input\\NPOINT")
    TH_inP = np.empty(shape=N+2)
    TC_inP = np.empty(shape=N+2)
    TH_outP = np.empty(shape=N+2)
    TC_outP = np.empty(shape=N+2)
    Td_inP = np.empty(shape=N+2)
    Td_outP = np.empty(shape=N+2)
    Td_e = np.empty(shape=N+2)

    for i in range(N+2):
        try:
            TH_inP[i]  = units.read(aspen, f"\\Data\\Blocks\\{bname}\\Output\\TEMP_HOT\\INLET\\{i+1}", units.TEMPERATURE_C)
            TC_inP[i]  = units.read(aspen, f"\\Data\\Blocks\\{bname}\\Output\\TEMP_CLD\\INLET\\{i+1}", units.TEMPERATURE_C)
            TH_outP[i] = units.read(aspen, f"\\Data\\Blocks\\{bname}\\Output\\TEMP_HOT\\OUTLET\\{i+1}", units.TEMPERATURE_C)
            TC_outP[i] = units.read(aspen, f"\\Data\\Blocks\\{bname}\\Output\\TEMP_CLD\\OUTLET\\{i+1}", units.TEMPERATURE_C)
            Td_inP[i]  = TH_inP[i] - TC_inP[i]
            Td_outP[i] = TH_outP[i] - TC_outP[i]
            Td_e[i]    = round(Td_inP[i] * (1 - i / (N + 1)) + Td_outP[i] * (i / (N + 1)), 2)
        except units.ReadError as e:
            logging.error(f"Error processing temperature points in heat exchanger '{bname}': {e}")
            Td_e[i] = np.nan  # Assign NaN or another placeholder

    Tmin = np.nanmin(Td_e)  # Use nanmin to ignore NaNs
    return [A, P, Tmin]


def getvar_extractor(bname, oname1, oname2, time, aspen):
    """
    Args:
        bname (String): Block name 
        oname1 (): 
        oname2 (): 
        time (): 
        aspen (String): Your Aspen Plus file 

    Returns:
        List: [Volume, Diameter, Pressure, Number of vessel] 
    """
    FV1 = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0", units.VOLUME_FLOW_M3_S)
    FV2 = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#1", units.VOLUME_FLOW_M3_S)
    P = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\B_PRES', units.PRESSURE_BARG)
    NT = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Input\\NSTAGE')
    FV_T = (FV1 + FV2) * 60 / (0.3048 ** 3)

    D = ((FV_T / 120 * 4 / np.pi) ** 0.5) * 0.3048
    L = (NT * 4 + 3 + 3) * 0.3048 
    V = np.pi * D * D * L
    n = 1 
    M = V
    while M > 628:
        n += 1
        M = V / n
    V = M
    D = (V * 2 / np.pi) ** (1/3)
    return [V, D, P, n]


def getvar_compressor(bname, aspen):
    """
    Args:
        bname (String): Block name
        aspen (String): Your Aspen Plus file

    Returns:
        Float: Works (kW) 
    """
    W = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\WNET', units.POWER_KW)
    return W


def getvar_pump(bname, aspen):
    """
    Args:
        bname (String): Block name
        aspen (String): Your Aspen Plus file

    Returns:
        List: [Shaft power (kW), Discharge pressure (barg)] 
    """
    oname = units.read(aspen, f"\\Data\\Flowsheet\\Section\\GLOBAL\\Input\\OUTSTRM\\{bname}\\#0")
    W = units.read(aspen, f'\\Data\\Blocks\\{bname}\\Output\\BRAKE_POWER', units.POWER_KW)
    P = units.read(aspen, f'\\Data\\Streams\\{oname}\\Output\\PRES_OUT\\MIXED', units.PRESSURE_BARG)
    return [W, P]

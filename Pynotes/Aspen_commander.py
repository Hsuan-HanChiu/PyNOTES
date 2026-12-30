import win32com.client as win32 
import os
try:
    from . import Economics as eco
    from . import Report
    from .Aspen_reader import read_equipment
    from .Units import ReadError
except ImportError: # Run from inside the Pynotes folder
    import Economics as eco
    import Report
    from Aspen_reader import read_equipment
    from Units import ReadError
import logging
import math

logging.basicConfig(level=logging.ERROR, format='%(asctime)s - %(levelname)s - %(message)s')

def link2aspen(Aspen_file, Visible=0, SuppressDialogs=1, Dispatch=37):
    filepath = os.path.join(os.path.abspath('.'), Aspen_file)
    aspen = win32.Dispatch('Apwn.Document.37.0') # 40.0 for Aspen V14
    aspen.InitFromFile2(filepath)
    aspen.Visible = 0
    aspen.SuppressDialogs = 1
    return aspen, filepath

_reported = set()

def _report(name, message):
    """Log once per block, not at every run of an optimization."""
    if (name, message) not in _reported:
        _reported.add((name, message))
        logging.error(message)

def _price(item, CEPCI):
    """[Capital cost (kUSD), Operating cost (kUSD/year)] of one Equipment, by Economics.py."""
    s = item.size
    if item.kind == 'column':
        # A column without reboiler needs no steam, however hot its bottom is
        Tb = s['Tbottom_C'] if s['reboiler_kW'] != 0 else min(s['Tbottom_C'], 100)
        return eco.column(s['diameter_m'], s['trays'], s['Ttop_C'], Tb,
                          s['condenser_kW'], s['reboiler_kW'], s['pressure_barg'], CEPCI)
    if item.kind == 'vessel':
        return eco.flash(s['volume_m3'], s['diameter_m'], s['pressure_barg'], s['count'], CEPCI)
    if item.kind == 'utility exchanger':
        Ti, To, Q = s['Tin_C'], s['Tout_C'], s['duty_kW']
        if item.block_type == 'FLASH2' and ((Q > 0 and To >= 254) or (Q < 0 and To < -46)):
            _report(item.name, f"No utility for the duty of flash '{item.name}'")
            return [0, 10**8] # Same penalty as in eco.column
        return eco.exchanger(Ti, To, Q, s['pressure_barg'], CEPCI)
    if item.kind == 'exchanger':
        if s['area_m2'] is None:
            _report(item.name, f"Temperature cross in the heat exchanger '{item.name}'")
            return [0, 10**8]
        return eco.heatx(s['area_m2'], s['pressure_barg'], CEPCI)
    if item.kind == 'reactor':
        return eco.reactor(s['volume_m3'], s['diameter_m'], s['Tin_C'], s['Tout_C'],
                           s['pressure_barg'], s['duty_kW'], s['count'], s['type'], CEPCI)
    if item.kind == 'compressor':
        return eco.compressor(s['work_kW'], CEPCI)
    if item.kind == 'pump':
        return eco.pump(s['work_kW'], s['pressure_barg'], CEPCI)
    raise ValueError(f"No price for equipment of kind '{item.kind}'")

def TAC_cal(aspen, batch=None):
    """Auto calculation of economic. Designed by Shiau-Jeng Shen.
    Calculated result in the unit of kUSD/year

    Args:
        aspen (String): Your Aspen Plus file
        batch (Dict): {block name: (r_time, liq_hold)} as getvar_reactor needs them.
            A RBatch block that is not given here is left out, with a message.

    Returns:
        Float: Total annual cost with specific PBY and CEPCI

    Raises:
        Units.ReadError: A result is missing, for example because the run failed
    """
    CEPCI = 821.1 # 2022 SEP
    pby = 3

    equipment, left_out = read_equipment(aspen, batch)
    for name, reason in left_out.items():
        _report(name, f"TAC does not contain block '{name}': {reason}")

    TCC = TOC = 0
    for item in equipment:
        for note in item.notes:
            _report(item.name, f"'{item.name}': {note}")
        cap_c, oper_c = _price(item, CEPCI)
        TCC += cap_c
        TOC += oper_c
    return round(TOC + TCC/pby, 2)

def _why_no_price(item, cost):
    """The reason why the numbers of _price are no real cost, or None."""
    s = item.size
    if item.kind == 'exchanger' and s['area_m2'] is None:
        return "temperature cross between the two process streams"
    if (item.kind == 'utility exchanger' and s['duty_kW'] < 0 and s['Tout_C'] < -46
            or max(cost) >= 10**8): # Economics.py marks a missing utility with 10**8
        return "no utility for this temperature"
    if item.kind in ('compressor', 'pump') and s['work_kW'] < 0:
        return f"the {item.kind} delivers work; it is running as a turbine"
    if not all(math.isfinite(c) for c in cost):
        return "the correlation gave no finite cost, usually a temperature cross with the utility"
    return None

def cost_report(aspen, batch=None, CEPCI=821.1, payback=3):
    """Cost of every block, in the same form as Idaes_economics.cost_report.

    TAC is that of TAC_cal. Where TAC_cal adds a penalty of 10**8 to steer an optimization
    away, this gives an error and no TAC.

    Args:
        aspen (String): Your Aspen Plus file, after a run
        batch (Dict): As in TAC_cal
        CEPCI (Float): 821.1 for 2022 Sep
        payback (Float): Years

    Returns:
        Dict: The report described in Report.py. Report.tea continues from it
    """
    report = {"units": {}, "uncosted": {}, "errors": {}}
    basis = {"CEPCI": CEPCI, "payback": payback}
    try:
        equipment, report["uncosted"] = read_equipment(aspen, batch)
    except ReadError as err:
        report["errors"]["flowsheet"] = str(err)
        return Report.finish(report, basis)

    for item in equipment:
        try:
            capital, operating = _price(item, CEPCI)
            reason = _why_no_price(item, (capital, operating))
        except UnboundLocalError: # Economics.py finds no price for an area that is not a number
            reason = "temperature cross with the utility"
        except (ArithmeticError, ValueError) as err:
            reason = f"{type(err).__name__}: {err}"
        if reason:
            report["errors"][item.name] = reason
            continue
        size = {k: float(v) for k, v in item.size.items() if k != 'type'}
        if item.kind == 'compressor':
            W = item.size['work_kW']
            size['machines'] = 0 if abs(W) < 1e-6 else max(1, int(W//3000)+1) # As in eco.compressor
        # A Flash2 with a duty is two pieces of equipment, a vessel and an exchanger
        unit = report["units"].setdefault(item.name, {
            "type": item.block_type, "capital": 0.0, "operating": 0.0,
            "size": {}, "notes": [], "Nnp": 0})
        unit["capital"] += float(capital)
        unit["operating"] += float(operating)
        unit["size"].update(size)
        unit["notes"] += item.notes
        unit["Nnp"] += Report.operated(item.kind, size)
    for name in report["errors"]: # Such as the vessel of a Flash2 whose duty has no price
        report["units"].pop(name, None)
    return Report.finish(report, basis)

def Aspen_saving(cost_t, aspen, best, folder_path, filename, var_input):
    """In order to save Aspen Plus file at the end or during the optimization.
    
    Args:
        cost_t (Float): Recorded calculation time.
        aspen (String): Aspen Plus execution file.
        best (List): List of variables that own the best score.
        path_folder (String): Path of the operating file.
        filename (String): Desired name for saving
    """
    path = os.path.join(folder_path, filename) + str(cost_t) + '.apw'    
    var_input(best, aspen)
    aspen.saveas(path)
    aspen.close()
    aspen.quit()

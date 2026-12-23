import win32com.client as win32 
import os
try:
    from . import Get_variable as apvar
    from . import Economics as eco
except ImportError: # Run from inside the Pynotes folder
    import Get_variable as apvar
    import Economics as eco
import numpy as np
import logging

logging.basicConfig(level=logging.ERROR, format='%(asctime)s - %(levelname)s - %(message)s')

def link2aspen(Aspen_file, Visible=0, SuppressDialogs=1, Dispatch=37):
    filepath = os.path.join(os.path.abspath('.'), Aspen_file)
    aspen = win32.Dispatch('Apwn.Document.37.0') # 40.0 for Aspen V14
    aspen.InitFromFile2(filepath)
    aspen.Visible = 0
    aspen.SuppressDialogs = 1
    return aspen, filepath

# Blocks that TAC_cal prices, and blocks that cost nothing by themselves
PRICED = ['RADFRAC', 'FLASH2', 'HEATER', 'RCSTR', 'RPLUG', 'RBATCH', 'HEATX', 'COMPR', 'PUMP']
FREE = ['MIXER', 'FSPLIT', 'VALVE', 'MULT', 'DUPL']
_reported = set()

def _left_out(bname, reason):
    """Say once per block that the TAC does not contain it."""
    if bname not in _reported:
        _reported.add(bname)
        logging.error(f"TAC does not contain block '{bname}': {reason}")

def TAC_cal(aspen, batch=None):
    """Auto calculation of economic. Designed by Shiau-Jeng Shen.
    Calculated result in the unit of kUSD/year

    Args:
        aspen (String): Your Aspen Plus file
        batch (Dict): {block name: (r_time, liq_hold)} as getvar_reactor needs them.
            A RBatch block that is not given here is left out, with a message.

    Returns:
        Float: Total annual cost with specific PBY and CEPCI
    """
    CEPCI = 821.1 # 2022 SEP
    pby = 3

    capital_cost_dict = {}
    ope_cost_dict = {}
    
    # Calculate Capital Cost of Distillation Tower
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if item.AttributeValue(6)=='RadFrac']:

        node = aspen.Application.Tree.FindNode(fr"\Data\Blocks\{bname}\Subobjects\Column Internals\INT-1\Subobjects\Sections\CS-1\Input\CA_DIAM\INT-1\CS-1")
        if node is None:
            logging.error(f"Default column diameter is used. '{bname}' needs to set the column internal specification")
            D = 0.68  # Assign default value or handle as needed
        else:
            D = node.Value
        
        V, NT, Tt, Tb, Qc, Qr, P = apvar.getvar_column(D, bname, aspen)
        cap_c, oper_c = eco.column(D, NT, Tt, Tb, Qc, Qr, P, CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    # Calculate Capital Cost of Flash
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if item.AttributeValue(6)=='Flash2']:
        V, D, P, n = apvar.getvar_flash(bname, 5, aspen)
        cap_c, oper_c = eco.flash(V, D, P, n, CEPCI)
        # The vessel has no duty in eco.flash, so a heater or cooler is added for it
        Ti, To, Q, P = apvar.getvar_exchanger(bname, aspen)
        if abs(Q) > 0.001:
            Tlow, Thigh = min(Ti, To), max(Ti, To)
            if Thigh - Tlow < 0.01:
                Thigh = Tlow + 0.01 # The mean temperature difference is 0/0 at equal temperatures
            if (Q > 0 and Thigh >= 254) or (Q < 0 and Tlow < -46):
                logging.error(f"No utility for the duty of flash '{bname}'")
                hx = [0, 10**8] # Same penalty as in eco.column
            elif Q > 0:
                hx = eco.exchanger(Tlow, Thigh, Q, P, CEPCI)
            else:
                hx = eco.exchanger(Thigh, Tlow, Q, P, CEPCI)
            cap_c, oper_c = cap_c + hx[0], oper_c + hx[1]
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    # Calculate Capital Cost of exchanger
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if item.AttributeValue(6)=='Heater']:
        Ti, To, Q, P = apvar.getvar_exchanger(bname, aspen)
        cap_c, oper_c = eco.exchanger(Ti, To, Q, P, CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    # Calculate Capital Cost of CSTR
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if item.AttributeValue(6)=='RCSTR']:
        V, D, Ti, To, P, Q, n = apvar.getvar_reactor(bname, None, None, aspen)
        cap_c, oper_c = eco.reactor(V, D, Ti, To, P, Q, n, "CSTR", CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    # Calculate Capital Cost of plug flow reactor
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if str(item.AttributeValue(6)).upper()=='RPLUG']:
        V, D, Ti, To, P, Q, n = apvar.getvar_reactor(bname, None, None, aspen)
        # V is already the volume of all tubes together, so it is one vessel
        cap_c, oper_c = eco.reactor(V, D, Ti, To, P, Q, 1, "PFR", CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    # Calculate Capital Cost of batch reactor
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if str(item.AttributeValue(6)).upper()=='RBATCH']:
        if not batch or bname not in batch:
            _left_out(bname, "give its residence time and liquid holdup, TAC_cal(aspen, batch={name: (r_time, liq_hold)})")
            continue
        r_time, liq_hold = batch[bname]
        V, D, Ti, To, P, Q, n = apvar.getvar_reactor(bname, r_time, liq_hold, aspen)
        cap_c, oper_c = eco.reactor(V, D, Ti, To, P, Q, n, "BATCH", CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    # Calculate Capital Cost of HeatX
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if item.AttributeValue(6)=='HeatX']:
        A, P, Tmin = apvar.getvar_heatx(bname, aspen)
        cap_c, oper_c = eco.heatx(A, P, CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c
    
    # Calculates Capital Cost for Compressor
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if item.AttributeValue(6)=='Compr']:
        W = apvar.getvar_compressor(bname, aspen)
        cap_c, oper_c = eco.compressor(W, CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    # Calculate Capital Cost of pump
    for bname in [item.name for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements if str(item.AttributeValue(6)).upper()=='PUMP']:
        W, P = apvar.getvar_pump(bname, aspen)
        cap_c, oper_c = eco.pump(W, P, CEPCI)
        capital_cost_dict[bname] = cap_c
        ope_cost_dict[bname] = oper_c

    for item in aspen.Tree.FindNode(r'\Data\Blocks').Elements:
        if str(item.AttributeValue(6)).upper() not in PRICED + FREE:
            _left_out(item.name, f"no cost correlation for {item.AttributeValue(6)}")

    TCC = sum(capital_cost_dict.values())
    TOC = sum(ope_cost_dict.values())
    TAC = round(TOC + TCC/pby, 2)
    return TAC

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
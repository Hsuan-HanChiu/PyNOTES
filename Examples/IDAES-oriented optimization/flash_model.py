"""Benzene/toluene feed, heated and then flashed. Inputs: heater outlet and flash duty."""
from pyomo.environ import ConcreteModel, TransformationFactory
from pyomo.network import Arc

from idaes.core import FlowsheetBlock
from idaes.core.util.initialization import propagate_state
from idaes.models.properties.activity_coeff_models.BTX_activity_coeff_VLE import (
    BTXParameterBlock,
)
from idaes.models.unit_models import Flash, Heater


def build(feed_benzene=0.5):
    m = ConcreteModel()
    m.fs = FlowsheetBlock(dynamic=False)
    m.fs.props = BTXParameterBlock(valid_phase=("Liq", "Vap"), activity_coeff_model="Ideal")
    m.fs.H101 = Heater(property_package=m.fs.props)
    m.fs.F101 = Flash(property_package=m.fs.props)
    m.fs.s1 = Arc(source=m.fs.H101.outlet, destination=m.fs.F101.inlet)
    TransformationFactory("network.expand_arcs").apply_to(m)

    m.fs.H101.inlet.flow_mol.fix(40)             # mol/s
    m.fs.H101.inlet.temperature.fix(300)         # K
    m.fs.H101.inlet.pressure.fix(101325)         # Pa
    m.fs.H101.inlet.mole_frac_comp[0, "benzene"].fix(feed_benzene)
    m.fs.H101.inlet.mole_frac_comp[0, "toluene"].fix(1 - feed_benzene)
    m.fs.H101.outlet.temperature.fix(368)        # K
    m.fs.F101.heat_duty.fix(0)                   # W
    m.fs.F101.deltaP.fix(0)                      # Pa

    m.fs.H101.initialize()
    propagate_state(m.fs.s1)
    m.fs.F101.initialize()
    return m


def benzene_in_vapour(model):
    """Benzene leaving as vapour, mol/s. A Pyomo expression, so ipopt can use it too."""
    out = model.m.fs.F101.vap_outlet
    return out.flow_mol[0] * out.mole_frac_comp[0, "benzene"]

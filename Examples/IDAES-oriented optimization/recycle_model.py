"""Heater and flash. Part of the liquid goes back to the feed, the vapour is condensed.

A recycle needs a first guess of the recycled stream and no pressure minimum in the mixer.
"""
from pyomo.environ import ConcreteModel, Constraint, TransformationFactory
from pyomo.network import Arc

from idaes.core import FlowsheetBlock
from idaes.core.util.initialization import propagate_state
from idaes.models.properties.activity_coeff_models.BTX_activity_coeff_VLE import (
    BTXParameterBlock,
)
from idaes.models.unit_models import Flash, Heater, Mixer, MomentumMixingType, Separator


def build():
    m = ConcreteModel()
    m.fs = FlowsheetBlock(dynamic=False)
    m.fs.props = BTXParameterBlock(valid_phase=("Liq", "Vap"), activity_coeff_model="Ideal")
    m.fs.M101 = Mixer(property_package=m.fs.props, inlet_list=["feed", "recycle"],
                      momentum_mixing_type=MomentumMixingType.none)
    m.fs.H101 = Heater(property_package=m.fs.props)
    m.fs.F101 = Flash(property_package=m.fs.props)
    m.fs.S101 = Separator(property_package=m.fs.props, outlet_list=["purge", "recycle"])
    m.fs.C101 = Heater(property_package=m.fs.props)

    m.fs.mixer_pressure = Constraint(
        expr=m.fs.M101.outlet.pressure[0] == m.fs.M101.feed.pressure[0])
    m.fs.s1 = Arc(source=m.fs.M101.outlet, destination=m.fs.H101.inlet)
    m.fs.s2 = Arc(source=m.fs.H101.outlet, destination=m.fs.F101.inlet)
    m.fs.s3 = Arc(source=m.fs.F101.liq_outlet, destination=m.fs.S101.inlet)
    m.fs.s4 = Arc(source=m.fs.F101.vap_outlet, destination=m.fs.C101.inlet)
    m.fs.s5 = Arc(source=m.fs.S101.recycle, destination=m.fs.M101.recycle)
    TransformationFactory("network.expand_arcs").apply_to(m)

    feed = m.fs.M101.feed
    feed.flow_mol.fix(40)                            # mol/s
    feed.temperature.fix(310)                        # K
    feed.pressure.fix(101325)                        # Pa
    feed.mole_frac_comp[0, "benzene"].fix(0.6)
    feed.mole_frac_comp[0, "toluene"].fix(0.4)
    m.fs.H101.outlet.temperature.fix(367)            # K
    m.fs.F101.heat_duty.fix(0)                       # W
    m.fs.F101.deltaP.fix(0)                          # Pa
    m.fs.S101.split_fraction[0, "recycle"].fix(0.5)
    m.fs.C101.outlet.temperature.fix(340)            # K

    guess = m.fs.M101.recycle
    guess.flow_mol[0] = 20
    guess.temperature[0] = 367
    guess.pressure[0] = 101325
    guess.mole_frac_comp[0, "benzene"] = 0.4
    guess.mole_frac_comp[0, "toluene"] = 0.6
    m.fs.M101.initialize()
    propagate_state(m.fs.s1)
    m.fs.H101.initialize()
    propagate_state(m.fs.s2)
    m.fs.F101.initialize()
    propagate_state(m.fs.s3)
    m.fs.S101.initialize()
    propagate_state(m.fs.s4)
    m.fs.C101.initialize()
    return m

"""Benzene/toluene tray column. n_trays and feed_tray are build arguments, because a
different number of trays is a different set of equations."""
from pyomo.environ import ConcreteModel

from idaes.core import FlowsheetBlock
from idaes.models.properties.activity_coeff_models.BTX_activity_coeff_VLE import (
    BTXParameterBlock,
)
from idaes.models_extra.column_models import TrayColumn
from idaes.models_extra.column_models.condenser import CondenserType, TemperatureSpec


def build(n_trays=10, feed_tray=5):
    m = ConcreteModel()
    m.fs = FlowsheetBlock(dynamic=False)
    m.fs.props = BTXParameterBlock(valid_phase=("Liq", "Vap"), activity_coeff_model="Ideal")
    m.fs.D101 = TrayColumn(
        number_of_trays=int(n_trays),
        feed_tray_location=int(feed_tray),
        condenser_type=CondenserType.totalCondenser,
        condenser_temperature_spec=TemperatureSpec.atBubblePoint,
        property_package=m.fs.props,
        has_heat_transfer=False,
        has_pressure_change=False,
    )
    m.fs.D101.feed.flow_mol.fix(40)              # mol/s
    m.fs.D101.feed.temperature.fix(368)          # K
    m.fs.D101.feed.pressure.fix(101325)          # Pa
    m.fs.D101.feed.mole_frac_comp[0, "benzene"].fix(0.5)
    m.fs.D101.feed.mole_frac_comp[0, "toluene"].fix(0.5)
    m.fs.D101.condenser.reflux_ratio.fix(1.4)
    m.fs.D101.condenser.condenser_pressure.fix(101325)
    m.fs.D101.reboiler.boilup_ratio.fix(1.3)
    m.fs.D101.initialize()
    return m

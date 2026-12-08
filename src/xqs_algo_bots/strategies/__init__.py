"""Participant strategies adapted from ABIDES."""

from .market_maker import AdaptiveMarketMakerAgent
from .momentum import MomentumAgent
from .noise import NoiseAgent
from .pov import POVExecutionAgent
from .value import ValueAgent

STRATEGIES = {
    "market-maker": AdaptiveMarketMakerAgent,
    "momentum": MomentumAgent,
    "noise": NoiseAgent,
    "pov": POVExecutionAgent,
    "value": ValueAgent,
}

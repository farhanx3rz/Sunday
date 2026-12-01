"""Gauntlet scenario registry."""

from .base import GauntletScenario
from .test_01_reasoning import Test01ReasoningAndPlanning
from .test_02_memory import Test02LongTermMemory
from .test_03_research import Test03Research
from .test_04_computer_op import Test04ComputerOperation
from .test_05_coding import Test05CodingOrchestrator
from .test_06_cross_session import Test06CrossSessionProject
from .test_07_multichannel import Test07MultichannelApproval
from .test_08_proactive import Test08ProactiveIntelligence
from .test_09_recovery import Test09RecoveryAndIdempotency
from .test_10_security import Test10SecurityAndAutonomy
from .test_11_mission_pa import Test11PersonalAssistantMission
from .test_12_mission_full import Test12FullSystemMission

__all__ = [
    "GauntletScenario",
    "Test01ReasoningAndPlanning",
    "Test02LongTermMemory",
    "Test03Research",
    "Test04ComputerOperation",
    "Test05CodingOrchestrator",
    "Test06CrossSessionProject",
    "Test07MultichannelApproval",
    "Test08ProactiveIntelligence",
    "Test09RecoveryAndIdempotency",
    "Test10SecurityAndAutonomy",
    "Test11PersonalAssistantMission",
    "Test12FullSystemMission",
]

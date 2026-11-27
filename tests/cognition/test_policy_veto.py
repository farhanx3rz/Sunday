"""Tests for ExecutionPolicy authorization, absolute veto, and proposal hash tampering rejection."""

import pytest

from sunday.cognition.errors import ProposalHashMismatchError
from sunday.cognition.schemas import ActionProposal, compute_canonical_proposal_hash
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision


class MockPolicy(ExecutionPolicy):
    def __init__(self, default_decision=PolicyDecision.ALLOW):
        self.default_decision = default_decision
        self.tool_rules = {}

    def set_tool_decision(self, tool_name, decision, reason="", requires_approval=False):
        self.tool_rules[tool_name] = ApprovalDecision(
            decision=decision,
            reason=reason,
            requires_approval=requires_approval or (decision == PolicyDecision.REQUIRE_APPROVAL),
        )

    def check_tool(self, tool_name_or_proposal, context=None):
        tool = tool_name_or_proposal
        if hasattr(tool_name_or_proposal, "tool_name"):
            tool = tool_name_or_proposal.tool_name
        elif hasattr(tool_name_or_proposal, "tool_id"):
            tool = tool_name_or_proposal.tool_id
        return self.tool_rules.get(
            tool,
            ApprovalDecision(
                decision=self.default_decision,
                reason=f"Default {self.default_decision.value}",
                requires_approval=(self.default_decision == PolicyDecision.REQUIRE_APPROVAL),
            ),
        )


class TestPolicyVeto:
    """Verifies policy decisions, proposal hashing, and tampering rejection."""

    def test_policy_allow_decision(self):
        policy = MockPolicy(PolicyDecision.ALLOW)
        prop = ActionProposal(action_id="1", tool_name="safe_reader", arguments={"path": "a.txt"})
        decision = policy.check_tool(prop)
        assert decision.decision == PolicyDecision.ALLOW

    def test_absolute_policy_deny_veto(self):
        policy = MockPolicy(PolicyDecision.ALLOW)
        policy.set_tool_decision("danger_tool", PolicyDecision.DENY, reason="Destructive action vetoed")
        prop = ActionProposal(action_id="2", tool_name="danger_tool", arguments={})
        decision = policy.check_tool(prop)
        assert decision.decision == PolicyDecision.DENY
        assert "vetoed" in decision.reason

    def test_policy_require_approval_handling(self):
        policy = MockPolicy(PolicyDecision.ALLOW)
        policy.set_tool_decision("deploy_prod", PolicyDecision.REQUIRE_APPROVAL, reason="Production deployment")
        prop = ActionProposal(action_id="3", tool_name="deploy_prod", arguments={}, side_effect=True)
        decision = policy.check_tool(prop)
        assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
        assert decision.requires_approval is True

    def test_canonical_proposal_hash_key_order_invariance(self):
        tool = "execute_sql"
        args1 = {"query": "SELECT 1;", "timeout": 30}
        args2 = {"timeout": 30, "query": "SELECT 1;"}
        h1 = compute_canonical_proposal_hash(tool, args1)
        h2 = compute_canonical_proposal_hash(tool, args2)
        assert h1 == h2
        assert len(h1) == 64

    def test_proposal_hash_tampering_rejection(self):
        prop = ActionProposal(action_id="4", tool_name="write_file", arguments={"path": "safe.txt"})
        assert prop.verify_hash() is True

        # Tampering with arguments must fail hash verification
        prop.arguments["path"] = "forbidden_system.dll"
        assert prop.verify_hash() is False
        with pytest.raises(ProposalHashMismatchError):
            prop.validate_integrity()

    def test_one_byte_flip_in_hash_rejected(self):
        prop = ActionProposal(action_id="5", tool_name="write_file", arguments={"path": "safe.txt"})
        correct_hash = prop.proposal_hash
        flipped_char = "0" if correct_hash[-1] != "0" else "1"
        prop.proposal_hash = correct_hash[:-1] + flipped_char
        assert prop.verify_hash() is False

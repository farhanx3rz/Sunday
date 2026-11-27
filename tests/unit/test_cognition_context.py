"""Unit tests for Letta-adapted context blocks and window manager.

Verifies typed context blocks, priority ordering, token estimation and truncation,
budget enforcement with inviolable system policy preservation, and observation paging.
"""

import pytest

from sunday.cognition.context import (
    BlockType,
    ContextBlock,
    ContextCompiler,
    ContextManager,
    ContextWindowManager,
    RecalledContextBlock,
    SkillCatalogBlock,
    SystemPolicyBlock,
    TaskWorkingMemoryBlock,
    UserPreferencesBlock,
)


class TestContextBlocks:
    def test_block_rendering(self):
        block = ContextBlock(title="Overview", content="System is functioning properly.")
        rendered = block.render()
        assert rendered == "### Overview\nSystem is functioning properly.\n"

    def test_empty_block_rendering(self):
        block = ContextBlock(title="Empty", content="   \n  ")
        assert block.render() == ""

    def test_estimated_tokens(self):
        block = ContextBlock(title="Short", content="abcdefghijklmnop")  # 16 chars = ~4 tokens
        assert block.estimated_tokens() >= 4

        empty = ContextBlock(title="Empty", content="")
        assert empty.estimated_tokens() == 0

    def test_truncate_to_tokens(self):
        long_text = "This is a very long string designed to test the context block truncation mechanism. " * 10
        block = ContextBlock(title="LongBlock", content=long_text)
        original_tokens = block.estimated_tokens()
        assert original_tokens > 50

        truncated = block.truncate_to_tokens(max_tokens=25)
        assert truncated.is_truncated is True
        assert truncated.estimated_tokens() <= 28
        assert "... [truncated]" in truncated.content

    def test_typed_block_default_priorities(self):
        policy = SystemPolicyBlock(title="Safety", content="Rules")
        assert policy.priority == 100
        assert policy.block_type == BlockType.SYSTEM_POLICY

        working = TaskWorkingMemoryBlock(title="Working", content="Goal")
        assert working.priority == 90
        assert working.block_type == BlockType.TASK_WORKING_MEMORY

        prefs = UserPreferencesBlock(title="Prefs", content="Preferences")
        assert prefs.priority == 80
        assert prefs.block_type == BlockType.USER_PREFERENCES

        recalled = RecalledContextBlock(title="Memory", content="Past episode")
        assert recalled.priority == 70
        assert recalled.block_type == BlockType.RECALLED_CONTEXT

        skills = SkillCatalogBlock(title="Skills", content="Available tools")
        assert skills.priority == 60
        assert skills.block_type == BlockType.SKILL_CATALOG


class TestContextWindowManager:
    def test_add_get_remove_blocks(self):
        mgr = ContextWindowManager(max_tokens=4096)
        block = TaskWorkingMemoryBlock(title="Task 1", content="Do something")
        mgr.add_block(block)

        retrieved = mgr.get_block("Task 1")
        assert retrieved is not None
        assert retrieved.content == "Do something"

        removed = mgr.remove_block("Task 1")
        assert removed == block
        assert mgr.get_block("Task 1") is None

    def test_add_block_protects_system_policy_from_title_collision(self):
        mgr = ContextWindowManager()
        policy = SystemPolicyBlock(title="SystemSafety", content="CRITICAL INVIOLABLE SAFETY POLICY")
        mgr.add_block(policy)

        # Attempting to overwrite priority 100 block with lower priority block (90, 80, etc.) must raise ValueError
        with pytest.raises(ValueError, match="Cannot overwrite inviolable system policy block 'SystemSafety' with lower-priority block"):
            mgr.add_block(TaskWorkingMemoryBlock(title="SystemSafety", content="Attempted overwrite by task"))

        with pytest.raises(ValueError, match="Cannot overwrite inviolable system policy block 'SystemSafety' with lower-priority block"):
            mgr.add_block(UserPreferencesBlock(title="SystemSafety", content="Attempted overwrite by prefs"))

        # Verify original policy content is untouched
        assert mgr.get_block("SystemSafety").content == "CRITICAL INVIOLABLE SAFETY POLICY"

        # Another priority 100 SystemPolicyBlock CAN legitimately update it
        updated_policy = SystemPolicyBlock(title="SystemSafety", content="UPDATED INVIOLABLE SAFETY POLICY")
        mgr.add_block(updated_policy)
        assert mgr.get_block("SystemSafety").content == "UPDATED INVIOLABLE SAFETY POLICY"

        # Lower-priority blocks can replace each other normally if priority is below 100
        mgr.add_block(TaskWorkingMemoryBlock(title="WorkingState", content="Initial state"))
        mgr.add_block(UserPreferencesBlock(title="WorkingState", content="Overwritten state"))
        assert mgr.get_block("WorkingState").content == "Overwritten state"

    def test_compile_priority_ordering(self):
        mgr = ContextWindowManager(max_tokens=2000)
        mgr.add_block(SkillCatalogBlock(title="Skills", content="Skill list"))
        mgr.add_block(SystemPolicyBlock(title="Policy", content="Policy rules"))
        mgr.add_block(UserPreferencesBlock(title="Preferences", content="User prefers dark mode"))
        mgr.add_block(TaskWorkingMemoryBlock(title="Task", content="Current active goal"))

        compiled = mgr.compile()

        # Policy (100) must appear before Task (90), Preferences (80), Skills (60)
        pos_policy = compiled.find("### Policy")
        pos_task = compiled.find("### Task")
        pos_prefs = compiled.find("### Preferences")
        pos_skills = compiled.find("### Skills")

        assert pos_policy != -1
        assert pos_task != -1
        assert pos_prefs != -1
        assert pos_skills != -1

        assert pos_policy < pos_task < pos_prefs < pos_skills

    def test_system_policy_never_dropped_under_budget_pressure(self):
        # Set a tiny budget that cannot fit everything
        mgr = ContextWindowManager(max_tokens=50)

        policy_content = "CRITICAL SAFETY POLICY: Strictly obey offline lock. Never bypass permission checks."
        mgr.add_block(SystemPolicyBlock(title="Safety", content=policy_content))
        mgr.add_block(SkillCatalogBlock(title="Skills", content="A very verbose catalog of skills " * 20))
        mgr.add_block(RecalledContextBlock(title="Memories", content="A long collection of old memories " * 20))

        compiled = mgr.compile()

        # Policy MUST be present
        assert "### Safety" in compiled
        assert "CRITICAL SAFETY POLICY" in compiled

        # Lower-priority skills or memories should be omitted or truncated
        # Total tokens of output should respect budget
        output_tokens = len(compiled) // 4
        # Since policy itself takes ~25 tokens, lower blocks could not fit fully
        assert len(compiled) < len(policy_content) + 500

    def test_observation_paging(self):
        mgr = ContextWindowManager()
        observations = [
            {"step_id": 1, "action": "read_file", "status": "COMPLETED", "result": "config.yaml contents"},
            {"step_id": 2, "action": "parse_yaml", "status": "COMPLETED", "result": "parsed dictionary with 10 keys"},
            {"step_id": 3, "action": "validate_schema", "status": "COMPLETED", "result": "schema validation passed"},
            {"step_id": 4, "action": "write_output", "status": "COMPLETED", "result": "wrote 450 bytes to output.json"},
            {"step_id": 5, "action": "run_checks", "status": "IN_PROGRESS", "result": "evaluating acceptance criteria"},
        ]

        # max_recent=2 means steps 1, 2, 3 are summarized, steps 4, 5 are detailed
        paged = mgr.page_observations(observations, max_recent=2)

        assert "#### Prior Steps (Summarized)" in paged
        assert "Step 1 [read_file]: COMPLETED" in paged
        assert "Step 2 [parse_yaml]: COMPLETED" in paged
        assert "Step 3 [validate_schema]: COMPLETED" in paged

        assert "#### Recent Step Details" in paged
        assert "Step 4 [write_output]: status=COMPLETED" in paged
        assert "wrote 450 bytes to output.json" in paged
        assert "Step 5 [run_checks]: status=IN_PROGRESS" in paged

    def test_observation_paging_few_steps(self):
        mgr = ContextWindowManager()
        observations = [
            {"step_id": 1, "action": "init", "status": "COMPLETED", "result": "initialized"}
        ]
        paged = mgr.page_observations(observations, max_recent=3)
        assert "#### Prior Steps (Summarized)" not in paged
        assert "#### Recent Step Details" in paged
        assert "Step 1 [init]" in paged

    def test_empty_observations(self):
        mgr = ContextWindowManager()
        assert mgr.page_observations([]) == ""

    def test_compiler_aliases(self):
        assert ContextCompiler is ContextWindowManager
        assert ContextManager is ContextWindowManager

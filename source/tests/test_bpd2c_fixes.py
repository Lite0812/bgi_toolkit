"""Regression tests for bpd2c semantic and structuring fixes."""
from __future__ import annotations

from pathlib import Path
import re
import sys

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = SOURCE_ROOT.parents[1]
BP_OUT_DIR = WORKSPACE_ROOT / "bp_out"

if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from bgi_toolkit.bpd2c.asm_parser import parse_assembly_text
from bgi_toolkit.bpd2c.emitter import emit_c
from bgi_toolkit.bpd2c.ir import BasicBlock, Statement
from bgi_toolkit.bpd2c.lifter import (
    fold_edge_stack_returns,
    fold_repeated_branch_targets,
    immediate_call_result_counts,
    lift_module,
)
from bgi_toolkit.bpd2c.pipeline import decompile_file


def _lift_and_emit(asm: str) -> tuple[str, str]:
    assembly = parse_assembly_text(asm)
    module = lift_module(assembly)
    ir_text = "\n".join(
        f"{block.label}:\n" + "\n".join(f"  {stmt.text}" for stmt in block.statements)
        for block in module.blocks
    )
    return ir_text, emit_c(module, include_source_comments=False)


class TestSyntheticFixes:
    def test_jc_test_code_ref_polarity_and_15bit_offset(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x6000);
    jc_test_code_ref(L_zero, 0x5bc8);
    jc_test_code_ref(L_nonzero, 0xdbc8);
    jc_test_code_ref_indexed(L_idx_zero, 0x4ca4, 0x2, 4);
    jc_test_code_ref_indexed(L_idx_nonzero, 0xcca4, 0x2, 4);
L_zero:
    ret();
L_nonzero:
    ret();
L_idx_zero:
    ret();
L_idx_nonzero:
    ret();
"""
        ir_text, _ = _lift_and_emit(asm)
        assert "if (!local_5bc8) goto L_zero;" in ir_text
        assert "if (local_5bc8) goto L_nonzero;" in ir_text
        assert "if (!load_indexed(local_4ca4, 0x2, 4)) goto L_idx_zero;" in ir_text
        assert "if (load_indexed(local_4ca4, 0x2, 4)) goto L_idx_nonzero;" in ir_text

    def test_16bit_frame_offsets_not_truncated(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0xa000);
    store_rel_typed_imm(0x9cbc, 0x2, 7);
    load_code_ref32(0x9cc0);
    pop_discard();
    load_code_ref_add_imm(0x9a0c, 4);
    pop_discard();
    load_code_ref_indexed_typed(0x980c, 0x2, 0);
    pop_discard();
    push_base_offset(0x9cc0);
    push_dword(123);
    store_ptr_typed(0x2);
    push_base_offset(0x9cc0);
    push_base_offset(0x10);
    memcpy_rel_stack(0x9884, 8);
    load_indirect_indexed(0x4a40, 0x8004, 4);
    pop_discard();
    cmp_code_ref_imm(0x0, 0x9cb0, 1);
    pop_discard();
    cmp_code_ref_indexed_imm(0x0, 0x980c, 0x2, 0, 1);
    pop_discard();
    jc_cmp_code_ref_imm(0x80, L_done, 0x9cb0, 2);
    jc_cmp_code_ref_indexed_imm(0x80, L_done, 0x5bd0, 0x2, 0, 3);
    store_rel_add32(0x9cb0, 0x8004, 1);
    store_affine_imm(0x9cb0, 10, 0x8004, 4);
    store_affine_rel(0x9cb0, 0x9a0c, 2, 0x8004, 4);
    load_affine_imm(100, 0x9cb0, 4);
    pop_discard();
    load_affine_stack(0x9cb0, 0, 0x9a0c, 4);
    pop_discard();
L_done:
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        for expected in (
            "local_9cbc",
            "local_9cc0",
            "local_9a0c",
            "local_980c",
            "local_9884",
            "local_9cb0",
            "local_5bd0",
        ):
            assert expected in ir_text, f"missing {expected} in IR:\n{ir_text}"
        from bgi_toolkit.bpd2c.emitter import StructuredEmitter
        emitter = StructuredEmitter(lift_module(parse_assembly_text(asm)), include_source_comments=False)
        assert "local_4a40" in emitter.variable_names
        assert "local_0a40" not in emitter.variable_names
        assert "local_1cc0" not in ir_text
        assert "local_1cbc" not in ir_text
        assert "local_1bd0" not in ir_text

    def test_store_indirect_add32_uses_arg2_width(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x40);
    store_indirect_add32(0x0010, 0x10, 0x8014, 1);
    store_indirect_add32(0x0010, 0x12, 0x4014, 2);
    store_indirect_add32(0x0010, 0x13, 0x0014, 3);
    ret();
"""
        ir_text, _ = _lift_and_emit(asm)
        assert "store_i32(local_0010 + 0x10, local_0014 + 1);" in ir_text
        assert "store_i16(local_0010 + 0x12, local_0014 + 2);" in ir_text
        assert "store_i8(local_0010 + 0x13, local_0014 + 3);" in ir_text

    def test_store_code_ref_indexed_typed_does_not_pop_stack(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x6000);
    push_dword(42);
    store_code_ref_indexed_typed(0x5bd0, 0x4, 0x2, 99);
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        assert "code_ref_indexed_store" not in ir_text
        assert "store_i32(local_5bd0 + 0x4, 99);" in ir_text
        assert "return 42;" in ir_text
        assert "stack_pop" not in c_text
        assert "vm_pop" not in c_text

    def test_fold_repeated_branch_targets_folds_three_way_guard(self) -> None:
        b0 = BasicBlock("b0", 1, [Statement("branch", "if (a) goto target;", (1,), "target", "a")], ["b1", "target"])
        b1 = BasicBlock("b1", 2, [Statement("branch", "if (b) goto target;", (2,), "target", "b")], ["b2", "target"])
        b2 = BasicBlock("b2", 3, [Statement("branch", "if (c) goto target;", (3,), "target", "c")], ["body", "target"])
        body = BasicBlock("body", 4, [Statement("effect", "work();", (4,))], ["target"])
        target = BasicBlock("target", 5, [Statement("return", "return;", (5,))], [])
        blocks = [b0, b1, b2, body, target]
        fold_repeated_branch_targets(blocks)
        assert b0.statements[0].condition == "((a) || (b)) || (c)"
        assert b0.statements[0].target == "target"
        assert not [s for s in b1.statements if s.kind == "branch"]
        assert not [s for s in b2.statements if s.kind == "branch"]

    def test_fold_edge_stack_returns_keeps_side_effects_in_return_block(self) -> None:
        b0 = BasicBlock(
            "b0",
            1,
            [
                Statement("stack", "vm_push(vm, 1);", (1,)),
                Statement("jump", "goto ret_blk;", (2,), "ret_blk"),
            ],
            ["ret_blk"],
        )
        b1 = BasicBlock(
            "b1",
            3,
            [Statement("jump", "goto ret_blk;", (3,), "ret_blk")],
            ["ret_blk"],
        )
        ret_blk = BasicBlock(
            "ret_blk",
            4,
            [
                Statement("effect", "sys1_quit();", (4,)),
                Statement("return", "return;", (5,)),
            ],
            [],
        )
        fold_edge_stack_returns([b0, b1, ret_blk])
        assert b0.successors == ["ret_blk"]
        assert any(s.text == "sys1_quit();" for s in ret_blk.statements)
        assert not any(s.kind == "return" for s in b0.statements)

    def test_deferred_result_opcode_followed_by_jc_has_result_count_one(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    pushx(0x2, [5, 0, 0]);
    sys1_wait_time_key();
    pushx(0x1, [0, 0]);
    push_dword(1);
    pushx(0x2, [250, 1, 1808]);
    grp1_object_alpha_control_start();
    jc(0x8, L_done);
    push_dword(2);
    pop_discard();
L_done:
    ret();
"""
        assembly = parse_assembly_text(asm)
        counts = immediate_call_result_counts(assembly)
        # Find grp1_object_alpha_control_start line
        alpha_line = next(
            item.line_no for item in assembly.items
            if getattr(item, "opcode", None) == "grp1_object_alpha_control_start"
        )
        assert counts.get(alpha_line) == 1
        ir_text, _ = _lift_and_emit(asm)
        assert "if (grp1_object_alpha_control_start(" in ir_text
        assert "result_L" not in ir_text

    def test_sprintf_and_return_ignore_dead_materialized_calls(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
    push_dword(1);
    grp1_bitmap_release();
    load_code_ref32(0x4);
    push_base_offset(0x80);
    push_string("value=% 5d");
    sprintf();
    sys1_unload_program();
    store_rel_typed_imm(0x8, 0x2, 99);
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        assert "return;" in ir_text
        assert "return values(" not in ir_text
        assert "void bpd_" in c_text
        sprintf_line = next(line for line in c_text.splitlines() if "sprintf(" in line)
        assert "result_L" not in sprintf_line

    def test_while_do_while_infinite_loop_protect_breaks_and_fallthrough(self) -> None:
        # 1) Infinite loop at end of enclosing if must preserve break.
        asm_inf = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x10);
    load_code_ref32(0x4);
    cmp_imm_jc(0x80, L_after, 0);
L_loop:
    sys1_yield();
    jc_cmp_code_ref_imm(0x80, L_after, 0x4, 1);
    jump_rel16(L_loop);
L_after:
    ret();
"""
        _, c_inf = _lift_and_emit(asm_inf)
        assert "break;" in c_inf

        # 2) While loop with conditional latch must emit do-while rather than dropping exit.
        asm_cond_latch = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x10);
    store_rel_typed_imm(0x4, 0x2, 0);
L_loop:
    jc_cmp_code_ref_imm(0x80, L_after, 0x8, 0);
    store_rel_add32(0x4, 0x8004, 1);
    jc_cmp_code_ref_imm(0x82, L_loop, 0x4, 32);
L_after:
    ret();
"""
        _, c_latch = _lift_and_emit(asm_cond_latch)
        assert "do {" in c_latch
        assert "break;" in c_latch
        assert "while (" in c_latch

        # 3) Infinite loop with fallthrough latch must emit trailing break.
        asm_fallthrough = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x10);
L_loop:
    sys1_yield();
    jc_cmp_code_ref_imm(0x80, L_loop, 0x4, 0);
    jc_cmp_code_ref_imm(0x80, L_loop, 0x8, 0);
L_after:
    sys1_quit();
    ret();
"""
        _, c_ft = _lift_and_emit(asm_fallthrough)
        assert "do {" in c_ft
        assert "while (!v1 || !v2);" in c_ft
        assert "sys1_quit();" in c_ft


@pytest.mark.skipif(not BP_OUT_DIR.is_dir(), reason="bp_out corpus not available")
class TestCorpusFixes:
    def test_sysmsg_preserves_quit_and_polarity(self) -> None:
        res = decompile_file(BP_OUT_DIR / "sysmsg.bpd", include_source_comments=False)
        assert "sys1_quit();" in res.c_source
        assert "if (!v1) goto L0000d;" in res.c_source

    def test_ipl_preserves_quit(self) -> None:
        res = decompile_file(BP_OUT_DIR / "ipl.bpd", include_source_comments=False)
        assert "sys1_quit();" in res.c_source

    def test_screensaver_inner_loop_breaks_on_fallthrough(self) -> None:
        res = decompile_file(BP_OUT_DIR / "screensaver.bpd", include_source_comments=False)
        assert re.search(r"\} while \(v1\[3\] < v8\);\s+break;", res.c_source)

    def test_scrmsg_loops_have_breaks_and_do_while(self) -> None:
        res = decompile_file(BP_OUT_DIR / "scrmsg.bpd", include_source_comments=False)
        m = re.search(r"static [^\n]*bpd_scrmsg_L0018b\([^)]*\)\n\{.*?\n\}", res.c_source, re.S)
        assert m is not None
        assert "do {" in m.group(0)
        assert "while (" in m.group(0)
        m2 = re.search(r"static [^\n]*bpd_scrmsg_L01002\([^)]*\)\n\{.*?\n\}", res.c_source, re.S)
        assert m2 is not None
        assert "break;" in m2.group(0)

    def test_title_deferred_alpha_branch_not_stolen_by_result_l163(self) -> None:
        res = decompile_file(BP_OUT_DIR / "title.bpd", include_source_comments=False)
        assert re.search(r"if \(!?grp1_object_alpha_control_start\(", res.c_source)
        assert "if (result_L163)" not in res.c_source

    def test_omakecg_no_raw_store_no_stack_pop_and_full_offsets(self) -> None:
        res = decompile_file(BP_OUT_DIR / "omakecg.bpd", include_source_comments=False)
        assert "code_ref_indexed_store" not in res.c_source
        assert "stack_pop" not in res.c_source
        ir_text = "\n".join(s.text for b in res.module.blocks for s in b.statements)
        assert "local_5bc8" in ir_text
        assert "local_5bd0" in ir_text

    def test_dbgmngr_sprintf_no_spurious_result_args(self) -> None:
        res = decompile_file(BP_OUT_DIR / "dbgmngr.bpd", include_source_comments=False)
        sprintf_lines = [line for line in res.c_source.splitlines() if "sprintf(" in line]
        assert sprintf_lines
        assert not any("result_L" in line for line in sprintf_lines)

    def test_usdtwnd_dynamic_calls_no_dead_result_args(self) -> None:
        res = decompile_file(BP_OUT_DIR / "usdtwnd.bpd", include_source_comments=False)
        for line in res.c_source.splitlines():
            if "userscript_41(" in line:
                assert "result_L163" not in line
            if "local_39d0(" in line or "v39d0" in line or "10000, 3)" in line:
                assert "result_L1129" not in line
                assert "result_L1133" not in line
                assert "result_L3682" not in line

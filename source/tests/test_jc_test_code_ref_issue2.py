"""De-identified regression tests for jc_test_code_ref / jc_test_code_ref_indexed polarity (Issue #2)."""
from __future__ import annotations

from pathlib import Path
import re
import struct
import sys

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[1]
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from bgi_toolkit.asdis.bp import bpas, bpdis, bpop
from bgi_toolkit.bpd2c.asm_parser import parse_assembly_file, parse_assembly_text
from bgi_toolkit.bpd2c.emitter import _negate_simplified_condition, emit_c
from bgi_toolkit.bpd2c.ir import BasicBlock, Statement
from bgi_toolkit.bpd2c.lifter import fold_constant_branches, lift_module


def _lift_and_emit(asm: str) -> tuple[str, str]:
    assembly = parse_assembly_text(asm)
    module = lift_module(assembly)
    ir_text = "\n".join(
        f"{block.label}:\n" + "\n".join(f"  {stmt.text}" for stmt in block.statements)
        for block in module.blocks
    )
    return ir_text, emit_c(module, include_source_comments=False)


def _roundtrip_bp(tmp_path: Path, asm: str, name: str = "fixture") -> tuple[bytes, str, str, str]:
    src_bpd = tmp_path / f"{name}.bpd"
    out_bp = tmp_path / f"{name}._bp"
    dis_bpd = tmp_path / f"{name}_dis.bpd"
    src_bpd.write_text(asm.lstrip(), encoding="utf-8")
    bpas.asm(str(src_bpd), output_path=str(out_bp), engine="current")
    bp_bytes = out_bp.read_bytes()
    bpdis.dis(str(out_bp), output_path=str(dis_bpd), engine="current")
    dis_text = dis_bpd.read_text(encoding="utf-8")
    assembly = parse_assembly_file(dis_bpd, engine="current")
    module = lift_module(assembly)
    ir_text = "\n".join(
        f"{block.label}:\n" + "\n".join(f"  {stmt.text}" for stmt in block.statements)
        for block in module.blocks
    )
    c_text = emit_c(module, include_source_comments=False)
    return bp_bytes, dis_text, ir_text, c_text


def _strip_header(bp_bytes: bytes) -> bytes:
    header_size = struct.unpack_from("<I", bp_bytes, 0)[0]
    return bp_bytes[header_size:]


def _eval_vm_branch(op: int, ref: int, value: int) -> tuple[int, bool]:
    """Reference semantics for native VM opcodes 0xDE and 0xDF.

    Returns (15-bit frame offset, whether the branch is taken).
    """
    assert op in (0xDE, 0xDF)
    offset = ref & 0x7FFF
    is_negative_ref = bool(ref & 0x8000)
    taken = (value != 0) if is_negative_ref else (value == 0)
    return offset, taken


def _parse_single_if_branch(c_text: str, marker: str) -> tuple[bool, str]:
    """Extract whether the marker appears under a negated condition or positive condition."""
    lines = [line.strip() for line in c_text.splitlines()]
    for index, line in enumerate(lines):
        if marker in line:
            for back in range(index - 1, -1, -1):
                header = lines[back]
                match = re.match(r"^if \((.+)\) \{$", header)
                if match:
                    cond = match.group(1).strip()
                    return cond.startswith("!"), cond
    raise AssertionError(f"Marker {marker!r} not found under an if statement in:\n{c_text}")


def _extract_if_else_bodies(c_text: str, marker_a: str, marker_b: str) -> dict[bool, str]:
    """Return {cond_truth_value_for_nonzero: body_marker} for a simple if/else."""
    lines = [line.strip() for line in c_text.splitlines()]
    if_idx = next(i for i, line in enumerate(lines) if re.match(r"^if \((.+)\) \{$", line))
    else_idx = next(i for i in range(if_idx + 1, len(lines)) if lines[i] == "} else {")
    end_idx = next(i for i in range(else_idx + 1, len(lines)) if lines[i] == "}")
    cond = re.match(r"^if \((.+)\) \{$", lines[if_idx]).group(1).strip()
    then_text = "\n".join(lines[if_idx + 1 : else_idx])
    else_text = "\n".join(lines[else_idx + 1 : end_idx])
    negated = cond.startswith("!")
    then_marker = marker_a if marker_a in then_text else marker_b
    else_marker = marker_b if marker_b in else_text else marker_a
    if negated:
        # if (!x) { then } else { else } -> val == 0 takes then, val != 0 takes else
        return {False: then_marker, True: else_marker}
    return {True: then_marker, False: else_marker}


class TestRawBytecodeRoundTrip:
    @pytest.mark.parametrize(
        "ref,expected_neg_prefix",
        [
            (0x0010, True),
            (0x5BC8, True),
            (0x8010, False),
            (0xDBC8, False),
        ],
    )
    def test_jc_test_code_ref_roundtrip_and_polarity(
        self, tmp_path: Path, ref: int, expected_neg_prefix: bool
    ) -> None:
        asm = f"""
#runtime-relative-branches
#bp-engine current
L00000:
    add_frame_imm(0x6000);
    jc_test_code_ref(L00010, {ref:#x});
    push_dword(101);
    pop_discard();
L00010:
    ret();
"""
        bp_bytes, dis_text, ir_text, c_text = _roundtrip_bp(tmp_path, asm, name=f"de_{ref:x}")
        code = _strip_header(bp_bytes)
        pos = code.index(b"\xde")
        op, rel, encoded_ref = struct.unpack_from("<BhH", code, pos)
        assert op == 0xDE
        assert encoded_ref == ref
        assert rel > 0

        offset = ref & 0x7FFF
        assert f"jc_test_code_ref(" in dis_text
        assert f"{ref:#x}" in dis_text

        target_var = f"local_{offset:04x}"
        expected_ir = f"if (!{target_var}) goto " if expected_neg_prefix else f"if ({target_var}) goto "
        assert expected_ir in ir_text

        # Forward skip: operation block runs on fall-through (opposite of jump taken).
        is_negated_if, cond = _parse_single_if_branch(c_text, "0x65")
        assert is_negated_if is (not expected_neg_prefix), f"Unexpected C guard {cond!r}:\n{c_text}"

    @pytest.mark.parametrize("type_id", [0x0, 0x1, 0x2])
    @pytest.mark.parametrize("disp", [0, 4, 8])
    @pytest.mark.parametrize("ref,expected_jump_if_zero", [(0x0024, True), (0x8024, False), (0x4CA4, True), (0xCCA4, False)])
    def test_jc_test_code_ref_indexed_roundtrip(
        self, tmp_path: Path, type_id: int, disp: int, ref: int, expected_jump_if_zero: bool
    ) -> None:
        asm = f"""
#runtime-relative-branches
#bp-engine current
L00000:
    add_frame_imm(0x6000);
    jc_test_code_ref_indexed(L00020, {ref:#x}, {type_id:#x}, {disp});
    push_dword(202);
    pop_discard();
L00020:
    ret();
"""
        bp_bytes, dis_text, ir_text, c_text = _roundtrip_bp(
            tmp_path, asm, name=f"df_{ref:x}_{type_id}_{disp}"
        )
        code = _strip_header(bp_bytes)
        pos = code.index(b"\xdf")
        op, rel, encoded_ref = struct.unpack_from("<BhH", code, pos)
        dec_type, dec_disp, _ = bpop.decode_typed_sleb128(code, pos + 5)
        assert op == 0xDF
        assert rel > 0
        assert encoded_ref == ref
        assert dec_type == type_id
        assert dec_disp == disp

        assert f"{ref:#x}, {type_id:#x}, {disp})" in dis_text
        offset = ref & 0x7FFF
        expr = f"load_indexed(local_{offset:04x}, {type_id:#x}, {disp})"
        if expected_jump_if_zero:
            assert f"if (!{expr}) goto " in ir_text
        else:
            assert f"if ({expr}) goto " in ir_text

        is_negated_if, cond = _parse_single_if_branch(c_text, "0xca")
        assert is_negated_if is (not expected_jump_if_zero), f"Unexpected C guard {cond!r}:\n{c_text}"


class TestControlFlowShapes:
    def test_positive_ref_forward_skip_executes_when_nonzero(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
    jc_test_code_ref(L_after, 0x0010);
    store_rel_typed_imm(0x0014, 0x2, 111);
L_after:
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        assert "if (!local_0010) goto L_after;" in ir_text
        is_negated_if, cond = _parse_single_if_branch(c_text, "111")
        assert not is_negated_if, f"Expected positive condition for nonzero path, got {cond!r}\n{c_text}"

    def test_negative_ref_forward_skip_executes_when_zero(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
    jc_test_code_ref(L_after, 0x8010);
    store_rel_typed_imm(0x0014, 0x2, 222);
L_after:
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        assert "if (local_0010) goto L_after;" in ir_text
        is_negated_if, cond = _parse_single_if_branch(c_text, "222")
        assert is_negated_if, f"Expected negated condition for zero path, got {cond!r}\n{c_text}"

    def test_positive_ref_backward_loop_continues_when_zero(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
L_loop:
    store_rel_typed_imm(0x0014, 0x2, 333);
    jc_test_code_ref(L_loop, 0x0010);
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        assert "if (!local_0010) goto L_loop;" in ir_text
        assert re.search(r"while \(!", c_text), f"Expected negated while condition:\n{c_text}"

    def test_negative_ref_backward_loop_continues_when_nonzero(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
L_loop:
    store_rel_typed_imm(0x0014, 0x2, 444);
    jc_test_code_ref(L_loop, 0x8010);
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        assert "if (local_0010) goto L_loop;" in ir_text
        while_match = re.search(r"while \((.+)\);", c_text)
        assert while_match is not None, f"Expected while condition:\n{c_text}"
        assert not while_match.group(1).strip().startswith("!")

    def test_indexed_backward_loop_positive_and_negative_ref(self) -> None:
        for ref, expect_negated in ((0x0020, True), (0x8020, False)):
            asm = f"""
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
L_loop:
    store_rel_typed_imm(0x0024, 0x2, 555);
    jc_test_code_ref_indexed(L_loop, {ref:#x}, 0x2, 4);
    ret();
"""
            ir_text, c_text = _lift_and_emit(asm)
            expected_expr = "load_indexed(local_0020, 0x2, 4)"
            if expect_negated:
                assert f"if (!{expected_expr}) goto L_loop;" in ir_text
                assert re.search(r"while \(!", c_text), c_text
            else:
                assert f"if ({expected_expr}) goto L_loop;" in ir_text
                while_match = re.search(r"while \((.+)\);", c_text)
                assert while_match is not None and not while_match.group(1).strip().startswith("!"), c_text

    @pytest.mark.parametrize("ref", [0x0010, 0x8010])
    def test_if_else_diamond_matches_vm_truth_table(self, ref: int) -> None:
        asm = f"""
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
    jc_test_code_ref(L_target, {ref:#x});
    store_rel_typed_imm(0x0014, 0x2, 7001);
    push_offset(L_end);
    jmp();
L_target:
    store_rel_typed_imm(0x0014, 0x2, 7002);
L_end:
    ret();
"""
        _, c_text = _lift_and_emit(asm)
        bodies = _extract_if_else_bodies(c_text, "7001", "7002")
        for value in (0, 1):
            _, taken = _eval_vm_branch(0xDE, ref, value)
            expected_marker = "7002" if taken else "7001"
            assert bodies[value != 0] == expected_marker, (
                f"ref={ref:#x} value={value}: VM expects {expected_marker}, C picked {bodies[value != 0]}\n{c_text}"
            )

    @pytest.mark.parametrize("ref", [0x0024, 0x8024])
    def test_indexed_if_else_diamond_matches_vm_truth_table(self, ref: int) -> None:
        asm = f"""
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
    jc_test_code_ref_indexed(L_target, {ref:#x}, 0x1, 8);
    store_rel_typed_imm(0x0014, 0x2, 8001);
    push_offset(L_end);
    jmp();
L_target:
    store_rel_typed_imm(0x0014, 0x2, 8002);
L_end:
    ret();
"""
        _, c_text = _lift_and_emit(asm)
        bodies = _extract_if_else_bodies(c_text, "8001", "8002")
        for value in (0, 1):
            _, taken = _eval_vm_branch(0xDF, ref, value)
            expected_marker = "8002" if taken else "8001"
            assert bodies[value != 0] == expected_marker, (
                f"ref={ref:#x} value={value}: VM expects {expected_marker}, C picked {bodies[value != 0]}\n{c_text}"
            )


class TestVmTruthTableAndRegressions:
    def test_reference_vm_truth_table(self) -> None:
        assert _eval_vm_branch(0xDE, 0x0010, 0) == (0x0010, True)
        assert _eval_vm_branch(0xDE, 0x0010, 1) == (0x0010, False)
        assert _eval_vm_branch(0xDE, 0x8010, 0) == (0x0010, False)
        assert _eval_vm_branch(0xDE, 0x8010, 1) == (0x0010, True)
        assert _eval_vm_branch(0xDF, 0x5BC8, 0) == (0x5BC8, True)
        assert _eval_vm_branch(0xDF, 0xDBC8, 5) == (0x5BC8, True)

    def test_fold_constant_branches_invalidates_out_param_address(self) -> None:
        asm = """
#runtime-relative-branches
#bp-engine current
entry:
    add_frame_imm(0x100);
    store_rel_typed_imm(0x000c, 0x2, 0);
    push_base_offset(0x000c);
    usr1(0x00);
    jc_test_code_ref(L_after, 0x000c);
    store_rel_typed_imm(0x0010, 0x2, 999);
L_after:
    ret();
"""
        ir_text, c_text = _lift_and_emit(asm)
        assert "if (!local_000c) goto L_after;" in ir_text
        assert "999" in c_text
        is_negated_if, cond = _parse_single_if_branch(c_text, "999")
        assert not is_negated_if, f"Expected nonzero guard preserved after out-param call, got {cond!r}\n{c_text}"

    def test_fold_constant_branches_still_folds_unmodified_constant(self) -> None:
        entry = BasicBlock(
            label="L0",
            source_line=1,
            statements=[
                Statement("store", "local_000c = 0;", (1,)),
                Statement("branch", "if (!local_000c) goto L2;", (2,), target="L2", condition="!local_000c"),
            ],
        )
        middle = BasicBlock(
            label="L1",
            source_line=3,
            statements=[Statement("store", "local_0010 = 123;", (3,))],
        )
        after = BasicBlock(
            label="L2",
            source_line=4,
            statements=[Statement("return", "return;", (4,))],
        )
        fold_constant_branches([entry, middle, after])
        assert entry.statements[-1].kind == "jump"
        assert entry.statements[-1].target == "L2"
        assert entry.successors == ["L2"]

    def test_negate_simplified_condition_preserves_demorgan_parentheses(self) -> None:
        assert _negate_simplified_condition("(a && b) || c") == "(!a || !b) && !c"
        assert _negate_simplified_condition("a || (b && c)") == "!a && (!b || !c)"
        # In C precedence, && binds tighter than ||, so !a && !b || !c is unambiguous.
        assert _negate_simplified_condition("(a || b) && c") == "!a && !b || !c"

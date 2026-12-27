"""Regression tests for BGI calls, label dispatch and Ren'Py output."""

from pathlib import Path
import pickle
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bgi_toolkit.bsd2c.asm_parser import parse_assembly_text
from bgi_toolkit.bsd2c.emitter import emit_module as emit_c
from bgi_toolkit.bsd2c.ir import BranchStmt
from bgi_toolkit.bsd2c.lifter import lift_module
from bgi_toolkit.bsd2c.pipeline import decompile_file, write_definitions
from bgi_toolkit.bsd2c.rpy_emitter import (
    RpyProjectScript,
    build_rpy_project_context,
    emit_module as emit_rpy,
)
from bgi_toolkit.bsd2c.signatures import param, signature


def lift(text, kind="bsb", **kwargs):
    return lift_module(parse_assembly_text(text), override_source_type=kind, **kwargs)


SELECT = """
push_dword(2);
push_base_offset(0);
load_base();
push_dword(4);
add();
store_base();
push_base_offset(4);
push_string("left");
move(2);
load_base();
push_dword(4);
add();
store_base();
push_base_offset(4);
push_string("right");
move(2);
push_string("");
push_string("_SelectEx");
f_01c();
load_base();
push_dword(8);
sub();
store_base();
ret();
"""


class ScriptSemantics(unittest.TestCase):
    def test_branch_sense_and_dispatch_with_forced_bsb(self):
        for jump, branch in (("jmp", "jc"), ("f_016", "f_017")):
            for value in (0, 1):
                with self.subTest(branch=branch, value=value):
                    mod = lift(f"""
                        push_offset(L00030);
                        {jump}();
                        L00010:
                        f_EnableWindow();
                        ret();
                        L00030:
                        push_dword(0);
                        f_IsRegisteredLabel();
                        push_offset(L00010);
                        {branch}(0x{value});
                        ret();
                    """)
                    cond, = [b.terminator for b in mod.functions[0].blocks if isinstance(b.terminator, BranchStmt)]
                    self.assertEqual(cond.jump_if_false, value == 0)
                    if value:
                        self.assertIn("if (f_IsRegisteredLabel(0)) goto L00010;", emit_c(mod))

    def test_argument_order_and_renpy_message_handler(self):
        mod = lift(r"""
            push_dword(8);
            push_dword(31);
            f_StoreValueToLocalWork();
            push_dword(31);
            push_dword(8);
            nargs(2);
            f_StoreValueToLocalWork();
            push_dword(0);
            push_dword(1);
            push_dword(0);
            push_string("name");
            push_string("one\ntwo\\n");
            f_PrintMessage();
            ret();
        """)
        self.assertEqual(emit_c(mod).count("f_StoreValueToLocalWork(31, 8);"), 2)
        self.assertIn(r'f_PrintMessage("one\ntwo\\n", "name", 0, 1, 0)', emit_c(mod))
        self.assertIn(r'bgi f_PrintMessage [0, 1, 0, "name", "one\ntwo\\n"]', emit_rpy(mod))

    def test_nested_dynamic_call_keeps_outer_value(self):
        mod = lift("""
            push_dword(6);
            f_LoadValueFromLocalWork();
            push_dword(17);
            push_string("Id");
            f_01c();
            nargs(2);
            f_StoreValueToLocalWork();
            ret();
        """, external_script_signatures={"Id": signature("Id", "long", param("n"))})
        self.assertIn("f_StoreValueToLocalWork(f_LoadValueFromLocalWork(6), Id(17));", emit_c(mod))
        self.assertIn("$ f_StoreValueToLocalWork([f_LoadValueFromLocalWork([6]), Id([17])])", emit_rpy(mod))

    def test_game_declaration_precedes_inferred_prototype(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inc = root / "Script" / "Include"
            inc.mkdir(parents=True)
            (inc / "BSS.h").write_text(
                "// @SystemCall 0x00e1 void Wrong();\n"
                "@SystemCall 0x00e1 long ReadSlot(long n);\n"
                "@SystemCall 0x00e0 void WriteSlot(long n, long value = 0);\n",
                encoding="cp932",
            )
            script = root / "out" / "example.bsd"
            script.parent.mkdir()
            script.write_text("""
                push_dword(7);
                push_dword(4);
                f_LoadValueFromLocalWork();
                nargs(2);
                f_StoreValueToLocalWork();
                push_dword(9);
                nargs(1);
                f_StoreValueToLocalWork();
                ret();
            """, encoding="utf-8")
            result = decompile_file(script)
            self.assertIn("f_WriteSlot(7, f_ReadSlot(4));", result.c_source)
            self.assertIn("f_WriteSlot(9);", result.c_source)
            definitions = write_definitions(result, root / "test.json")
            again = decompile_file(script, definitions_override_path=definitions)
            self.assertEqual(result.c_source, again.c_source)
            sig = again.project_definitions.external_signatures["WriteSlot"]
            self.assertEqual(pickle.loads(pickle.dumps(sig)).required_arg_count, 1)

    def test_older_source_cannot_suppress_a_bsd_return(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inc = root / "Script" / "Include"
            inc.mkdir(parents=True)
            (inc / "BSS.h").write_text("", encoding="utf-8")
            (inc / "example.h").write_text("@Function void main();", encoding="utf-8")
            script = root / "example.bsd"
            script.write_text("push_dword(17);\nf_01d();\n", encoding="utf-8")
            c = decompile_file(script).c_source
            self.assertIn("long main(void)", c)
            self.assertIn("return 17;", c)

    def test_explicit_count_keeps_omitted_default_out_of_outer_call(self):
        mod = lift("""
            push_dword(6);
            push_dword(17);
            push_string("Option");
            nargs(1);
            f_01c();
            nargs(2);
            f_StoreValueToLocalWork();
            ret();
        """, external_script_signatures={
            "Option": signature("Option", "long", param("value"), param("mode", default=0)),
        })
        self.assertIn("f_StoreValueToLocalWork(6, Option(17));", emit_c(mod))

    def test_string_copy_and_bsc_entry(self):
        mod = lift("""
            push_base_offset(32);
            push_string("map");
            f_048();
            push_base_offset(32);
            f_01d();
        """, "bsc", external_script_signatures={"main": signature("main", "char*")})
        c = emit_c(mod)
        self.assertIn("static char v32[32];", c)
        self.assertIn('f_CopyStrings(v32, "map");', c)
        self.assertIn("return v32;", c)
        self.assertIn("label map_view:\n    $ bgi_entry_map_view()", emit_rpy(mod, script_label="map_view"))

    def test_early_return_does_not_bypass_caller_and_choices_store_results(self):
        helper = lift("""
            push_dword(50);
            f_GetGlobalFlag();
            push_offset(L00020);
            jc(1);
            ret();
            L00020:
        """ + SELECT)
        caller = lift("""
            push_string("Options");
            push_dword(0);
            f_RegisterLabel();
            f_CallScript();
            push_dword(0);
            f_LoadValueFromLocalWork();
            push_dword(1);
            eq();
            push_offset(L00060);
            jc(0);
            push_string("Route_B");
            push_dword(0);
            f_RegisterLabel();
            f_JumpScriptEx();
            L00060:
            ret();
        """)
        ctx = build_rpy_project_context([
            RpyProjectScript("options", "options", helper),
            RpyProjectScript("start", "start", caller),
        ])
        self.assertIn('_SelectEx(2, ((char*[]){"left", "right"}), "");', emit_c(helper))
        rpy = emit_rpy(helper, "options", "options", ctx)
        self.assertIn("bgi f_StoreValueToLocalWork [0, 1]", rpy)
        rpy = emit_rpy(caller, "start", "start", ctx)
        self.assertIn('bgi f_CallScript ["options"]', rpy)
        self.assertIn("jump route_b", rpy)

    def test_label_operand_is_a_string_and_label_is_preserved(self):
        mod = lift("""
            push_string("done");
            push_offset(L00090);
            push_dword(2);
            nargs(2);
            f_EnableLabelJumping();
            f_EnableWindow();
            L00090:
            ret();
        """)
        rpy = emit_rpy(mod, "intro")
        self.assertIn('bgi f_EnableLabelJumping ["intro_L00090", 2]', rpy)
        self.assertIn("label intro_L00090:", rpy)

    def test_case_chain_does_not_swallow_a_separate_route(self):
        mod = lift("""
            push_dword(9);
            f_GetLocalFlag();
            push_offset(L00030);
            jc(1);
            push_dword(7);
            f_LoadValueFromLocalWork();
            push_dword(1);
            eq();
            push_offset(L00040);
            jc(0);
            push_offset(L00060);
            jmp();
            L00030:
            push_string("separate_route");
            f_CallScript();
            push_offset(L00060);
            jmp();
            L00040:
            push_dword(7);
            f_LoadValueFromLocalWork();
            push_dword(2);
            eq();
            push_offset(L00050);
            jc(0);
            push_offset(L00060);
            jmp();
            L00050:
            f_EnableWindow();
            L00060:
            ret();
        """, optimize=False)
        self.assertEqual(emit_c(mod).count('f_CallScript("separate_route");'), 1)
        self.assertIn('bgi f_CallScript ["separate_route"]', emit_rpy(mod))


if __name__ == "__main__":
    unittest.main()

"""Round trips for dialog sources, parameter roles and function selections."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bgi_toolkit.asdis.common import bgi_dialog_json as dialog
from bgi_toolkit.asdis.common import bgi_dialog_txt as txt
from bgi_toolkit.asdis.common.dialog_analysis import analyze_calls, describe_calls
from bgi_toolkit.asdis.common.text_scan import merge_scan_groups


HISTORY = """\
push_dword(0);
push_string("Opening.");
nargs(2);
f_RegisterTextToHistory();
push_string("A");
push_string("Next<");
nargs(2);
msg_::f_143();
ret();
"""

ICON = """\
push_base_offset(128);
push_dword(16);
add();
push_string("button_off");
move(2);
push_base_offset(128);
push_dword(36);
add();
push_string("First");
move(2);
push_base_offset(128);
push_dword(1);
push_dword(64);
mul();
add();
push_dword(40);
add();
push_string("Second");
move(2);
push_dword(0);
push_string("click");
push_string("hover");
push_dword(0);
push_base_offset(128);
push_dword(2);
f_SelectIconEx();
ret();
"""


def entries(source, rules=None):
    return dialog.extract_dialog_entries(source.splitlines(keepends=True), rules)


def groups(source):
    return describe_calls(analyze_calls(source.splitlines(keepends=True)))


class DialogSources(unittest.TestCase):
    def test_history_roles_and_raw_names(self):
        history, = groups(HISTORY)
        self.assertEqual(history["function"], "f_143")
        self.assertTrue(history["enabled"])
        self.assertEqual([row["auto_role"] for row in history["arguments"]], ["name", "message"])
        self.assertEqual([(e["name"], e["message"]) for e in entries(HISTORY)],
                         [(None, "Opening."), ("A", "Next")])
        self.assertEqual(entries(HISTORY, "f_143:1=ignore 2=ignore"), [])
        self.assertEqual([e["name"] for e in entries(HISTORY, "f_143:1=ignore")], [None, None])

    def test_icon_fields_and_resource_arguments(self):
        group, = groups(ICON)
        roles = {row["position"]: row["auto_role"] for row in group["arguments"]}
        self.assertEqual(roles, {2: "select", 4: "ignore", 5: "ignore"})
        self.assertEqual([(e["is_select"], e["message"]) for e in entries(ICON)],
                         [(True, "First"), (True, "Second")])
        self.assertEqual(entries(ICON, "f_169:2=ignore"), [])
        self.assertEqual([e["message"] for e in entries(ICON, "f_169:2=ignore 4=message")], ["hover"])

    def test_alternative_writes_reach_custom_call(self):
        source = """\
push_dword(9);
f_GetGlobalFlag();
push_offset(L00090);
jc(0);
push_base_offset(32);
push_string("left");
f_048();
push_offset(L000a0);
jmp();
L00090:
push_base_offset(32);
push_string("right");
f_048();
L000a0:
push_base_offset(32);
push_string("_Prompt");
f_01c();
ret();
"""
        group = next(x for x in groups(source) if x["function"] == "Prompt")
        self.assertEqual(group["arguments"][0]["samples"], ["left", "right"])
        self.assertFalse(group["enabled"])
        self.assertEqual(entries(source), [])
        self.assertEqual([e["message"] for e in entries(source, "_Prompt:1=select")],
                         ["left", "right"])
        repeated = source.replace("right", "left")
        self.assertEqual(len(entries(repeated, "Prompt")), 2)

    def test_unrelated_store_and_mask_do_not_become_options(self):
        source = """\
push_base_offset(8);
push_string("Unused");
move(2);
push_string("mask");
push_dword(0);
push_dword(1);
push_dword(0);
push_dword(1);
push_string("Choose");
push_string("SelectColor");
f_01c();
ret();
"""
        self.assertEqual([(e["is_select"], e["message"]) for e in entries(source)], [(False, "Choose")])

    def test_merge_across_files(self):
        result = {}
        merge_scan_groups(result, groups(HISTORY.split('push_string("A");')[0]), "first")
        merge_scan_groups(result, groups(HISTORY), "second")
        history = result["f_143"]
        self.assertEqual(history["calls"], 3)
        self.assertEqual({r["position"] for r in history["arguments"]}, {1, 2})

    def test_json_and_txt_translation_at_original_positions(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            src = folder / "original.bsd"
            data, text = folder / "out.json", folder / "out.txt"
            source = HISTORY.replace("ret();\n", "") + ICON
            src.write_text(source, encoding="utf-8")
            self.assertEqual(dialog.extract_dialog_json_from_bsd(src, data), 4)
            self.assertEqual(txt.extract_dialog_txt_from_bsd(src, text), (4, 5))
            records = json.loads(data.read_text("utf-8"))
            self.assertEqual(records[1], {"name": "A", "message": "Next"})
            records[1]["message"] = "改"
            records[-1]["message"] = "选项"
            data.write_text(json.dumps(records), encoding="utf-8")
            content = text.read_text("utf-8").replace("T★Next", "T★改").replace("S★Second", "S★选项")
            text.write_text(content, encoding="utf-8")
            expected = source.replace("Next<", "改<").replace("Second", "选项")
            for fn, translation in ((dialog.import_dialog_json_to_bsd, data),
                                    (txt.import_dialog_txt_to_bsd, text)):
                dest = folder / "translated.bsd"
                fn(src, translation, dest)
                self.assertEqual(dest.read_text("utf-8"), expected)

    def test_v0_inline_sources(self):
        body = '#v0\nf_SetName("Sam");\nf_PrintMessage("Hello.");\nf_Select("Yes", "No");\nret();\n'
        first, yes, no = entries(body)
        self.assertEqual((first["name"], first["message"]), ("Sam", "Hello."))
        self.assertEqual([yes["message_arg_index"], no["message_arg_index"]], [0, 1])


class DialogRoleUI(unittest.TestCase):
    def test_reenable_saved_function(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PyQt6.QtCore import Qt
            from PyQt6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PyQt6 is not installed")
        from bgi_toolkit.gui.dialog_functions import TextFunctionDialog
        from bgi_toolkit.asdis.service import AsdisOptions
        app = QApplication.instance() or QApplication([])
        scan = {"groups": groups(HISTORY), "scanned": 1, "errors": [], "all_functions_scanned": True}
        def page(rules):
            return TextFunctionDialog(".", AsdisOptions(), rules, scan_result=scan)
        first = page("")
        first.tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Unchecked)
        rules = first.rule_text()
        self.assertEqual(entries(HISTORY, rules), [])
        second = page(rules)
        self.assertEqual(second.tree.topLevelItem(0).checkState(0), Qt.CheckState.Unchecked)
        second.tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(entries(HISTORY, second.rule_text()), entries(HISTORY))
        first.close()
        second.close()
        app.processEvents()

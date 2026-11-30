"""Mencegah bug 'cannot access local variable X where it is not associated with a value':
import di DALAM fungsi dengan nama yang sama dengan import tingkat-modul membuat nama itu lokal di seluruh fungsi."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ShadowedImportTests(unittest.TestCase):
    def test_no_function_level_import_shadows_module_import(self):
        problems = []
        for py in list((ROOT / "app").rglob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"))
            top = set()
            for n in tree.body:
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    for a in n.names:
                        top.add((a.asname or a.name).split(".")[0])
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                parent_of = {}
                for par in ast.walk(fn):
                    for ch in ast.iter_child_nodes(par):
                        parent_of[id(ch)] = par
                for n in ast.walk(fn):
                    if not isinstance(n, (ast.Import, ast.ImportFrom)):
                        continue
                    par = parent_of[id(n)]
                    for a in n.names:
                        name = (a.asname or a.name).split(".")[0]
                        if name not in top:
                            continue
                        uses = [m.lineno for m in ast.walk(fn) if isinstance(m, ast.Name) and m.id == name]
                        # impor langsung di badan fungsi: aman setelahnya. Impor di dalam if/try/for: nama lokal di SELURUH fungsi,
                        # jadi pemakaian di luar blok itu (atau sebelum impor) memicu UnboundLocalError.
                        limit = float("inf") if par is fn else par.end_lineno
                        if any(u < n.lineno or u > limit for u in uses):
                            problems.append(f"{py.relative_to(ROOT)}:{n.lineno} {fn.name}() mengimpor ulang '{name}'")

        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()

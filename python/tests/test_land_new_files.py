"""land.py must commit every new file or refuse to start (v0.5.756 left
python/table_ledger.py out of its commit while its test went in)."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import land  # noqa: E402


def _repo(tmp_path, *files):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for f in files:
        p = tmp_path / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    return tmp_path


def test_a_new_tool_beside_land_py_is_staged(tmp_path):
    assert land.left_out(_repo(tmp_path, "python/table_ledger.py", "python/h2g/a.py")) == []


def test_a_new_file_no_root_covers_is_named(tmp_path):
    assert land.left_out(_repo(tmp_path, "python/other/x.py", "python/a.py")) == ["python/other/x.py"]

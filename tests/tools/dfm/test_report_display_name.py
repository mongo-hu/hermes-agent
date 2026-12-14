"""Cover preflight uses real font geometry and never mutates model identity."""
from copy import deepcopy
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from tools.dfm.errors import DFMError
from tools.dfm.reporting import display_name


FIXTURES = json.loads((Path(__file__).with_name("fixtures") / "report_display_names.json").read_text(encoding="utf-8"))


@pytest.fixture
def real_layout():
    pytest.importorskip("budoux")
    pytest.importorskip("playwright.sync_api")
    display_name._measure.cache_clear()


@pytest.mark.parametrize("name", ["part.step", "part.STP", r"D:\models\part", "file:///models/part", r"\\host\model", "/models/part"])
def test_filename_or_absolute_path_is_not_a_report_display_name(name):
    with pytest.raises(DFMError) as error:
        display_name.validate_report_display_name(name)
    assert error.value.code == "report_display_name_invalid"
    assert error.value.details == {"field": "report_display_name", "next_action": "plan"}


@pytest.mark.parametrize("name", ["", "  ", 42, {}, "部件\x00甲", "部件\u202e甲"])
def test_invalid_explicit_name_is_not_replaced_by_default(name):
    with pytest.raises(DFMError) as error:
        display_name.validate_report_display_name(name)
    assert error.value.code == "report_display_name_invalid"


def test_name_cleanup_preserves_engineering_punctuation():
    assert display_name._normalise_name("  前壳.v2 / mm\n组件  ") == "前壳.v2 / mm 组件"
    assert display_name._normalise_name(None) == "零件分析"


def test_fixed_cover_labels_are_not_audited_as_part_of_the_name():
    fields = {"ruleset": "规则集 V1.2", "report_number": "DFM-V2.3"}
    measured = display_name.validate_report_display_name("壳体", cover_fields=fields)
    assert all(measured["cover_fields"][key] == value for key, value in fields.items())


def test_system_font_substitution_is_measured_and_recorded(real_layout):
    value = display_name.validate_report_display_name("部件\U0001f9ea", cover_fields={"process": "注塑\U0001f9ea"})
    assert value["preflight"]["method"] == "chromium", json.dumps(value["preflight"], ensure_ascii=True)
    fonts = value["preflight"]["font_fallback"]
    assert fonts["name_characters"] == ["\U0001f9ea"]
    assert "\U0001f9ea" in fonts["field_characters"]
    assert fonts["system_families"]
    assert fonts["coverage_status"] == "system_fonts_observed_coverage_unverified"
    # A system font having a name is not proof that it has every requested glyph.
    assert fonts["possible_missing_characters"] == ["\U0001f9ea"]
    display_name.validate_frozen_display_name(value)


@pytest.mark.parametrize("key", ["short", "six", "eight", "rare"])
def test_saved_measurements_validate_without_browser_or_word_break_dependency(key, monkeypatch):
    monkeypatch.setattr(display_name, "_run_worker", lambda *args, **kwargs: pytest.fail("Frozen metadata must not start Chromium"))
    original = deepcopy(FIXTURES[key])
    display_name.validate_frozen_display_name(FIXTURES[key])
    assert FIXTURES[key] == original


@pytest.mark.parametrize("change", [
    {"text": "changed"}, {"tokens": ["other"]}, {"font_size": 44},
    {"font_size": 36, "line_count": 9}, {"line_count": True},
    {"font_sha256": "0" * 64}, {"layout_version": "future"},
    {"title_height": 1}, {"title_margin_top": float("nan")},
    {"cover_fields": {}}, {"text": None},
])
def test_invalid_or_changed_saved_measurement_is_rejected(change):
    value = {**deepcopy(FIXTURES["short"]), **change}
    with pytest.raises(DFMError) as error:
        display_name.validate_frozen_display_name(value)
    assert error.value.code == "report_display_name_invalid"


def test_unsupported_nested_extension_survives_validation():
    value = {**deepcopy(FIXTURES["short"]), "future_extension": {"nested": [1, 2, 3]}}
    original = deepcopy(value)
    display_name.validate_frozen_display_name(value)
    assert value == original


@pytest.mark.parametrize("key,size,lines", [("six", 48, 6), ("eight", 36, 8)])
def test_real_accepted_cover_boundaries(real_layout, key, size, lines):
    measured = display_name.validate_report_display_name(FIXTURES[key]["text"])
    assert measured["preflight"]["method"] == "chromium"
    assert (measured["font_size"], measured["line_count"]) == (size, lines)
    assert "".join(measured["tokens"]) == FIXTURES[key]["text"]
    display_name.validate_frozen_display_name(measured)


def test_real_overflow_is_rejected_not_truncated(real_layout):
    name = "超长名称需要调整报告显示名" * 30
    with pytest.raises(DFMError) as error:
        display_name.validate_report_display_name(name)
    assert error.value.code == "report_display_name_too_long"
    assert error.value.details["next_action"] == "plan"


def test_real_glyph_outside_base_subset_uses_full_static_cover_font(real_layout):
    value = display_name.validate_report_display_name("龘型壳体")
    assert value["text"] == "龘型壳体"
    assert value["font_size"] == 48
    assert value["font_sha256"] == FIXTURES["rare"]["font_sha256"]


def test_cache_returns_independent_metadata_and_does_not_relaunch_browser(real_layout, monkeypatch):
    first = display_name.validate_report_display_name("前壳 A 款")
    monkeypatch.setattr(display_name, "_run_worker", lambda *args, **kwargs: pytest.fail("Identical preflight must reuse measurement"))
    first["tokens"].append("changed")
    first["cover_fields"]["process"] = "changed"
    second = display_name.validate_report_display_name("前壳 A 款")
    assert "".join(second["tokens"]) == second["text"]
    assert second["cover_fields"]["process"] == "注塑"


def test_browser_failure_uses_recorded_conservative_limit_without_exposing_paths(real_layout, monkeypatch):
    monkeypatch.setattr(display_name, "_run_worker", lambda *args, **kwargs: subprocess.CompletedProcess([], 1, "", "D:/private/browser/debug traceback"))
    value = display_name.validate_report_display_name("未测量的名称")
    assert value["preflight"]["method"] == "conservative"
    assert value["preflight"]["reasons"] == ["measurement_process_failed"]
    assert value["preflight"]["estimated"] is True
    assert "private" not in str(value)
    display_name.validate_frozen_display_name(value)


@pytest.mark.parametrize("length,size,lines,limit", [(1,48,1,60),(60,48,6,60),(61,36,5,100),(100,36,8,100)])
def test_conservative_exact_character_boundaries(length, size, lines, limit, monkeypatch):
    display_name._measure.cache_clear()
    monkeypatch.setattr(display_name, "_run_worker", lambda *a, **kw: subprocess.CompletedProcess([], 0, '{"error":"chromium_missing"}', ""))
    value = display_name.validate_report_display_name("壳" * length)
    assert (value["font_size"], value["line_count"]) == (size, lines)
    assert value["preflight"]["conservative_units"] == length
    assert value["preflight"]["limit"] == limit
    assert value["preflight"]["reasons"] == ["chromium_missing"]
    display_name.validate_frozen_display_name(value)


def test_conservative_overflow_still_requests_display_name_change(monkeypatch):
    display_name._measure.cache_clear()
    monkeypatch.setattr(display_name, "_run_worker", lambda *a, **kw: subprocess.CompletedProcess([], 0, '{"error":"chromium_missing"}', ""))
    with pytest.raises(DFMError) as error:
        display_name.validate_report_display_name("壳" * 101)
    assert error.value.code == "report_display_name_too_long"
    assert error.value.details["field"] == "report_display_name"
    assert error.value.details["next_action"] == "plan"
    assert error.value.details["method"] == "conservative"


@pytest.mark.parametrize("outcome,reason", [
    ("timeout", "measurement_timeout"), ("oserror", "measurement_process_unavailable"),
    ("bad_json", "measurement_result_invalid"), ("bad_fields", "measurement_result_invalid"),
    ("launch", "chromium_launch_failed"), ("layout", "layout_failed"),
    ("word_break", "word_break_unavailable"), ("unknown_error", "measurement_process_failed"),
])
def test_environment_failure_never_becomes_blocking_unavailable(outcome, reason, monkeypatch):
    display_name._measure.cache_clear()
    def run(*args, **kwargs):
        assert 0 < kwargs["timeout"] <= 8
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
        if outcome == "oserror":
            raise OSError("D:/private/unavailable")
        output = {"bad_json": "[", "bad_fields": '{"valid":true}',
                  "launch": '{"error":"chromium_launch_failed"}', "layout": '{"error":"layout_failed"}',
                  "word_break": '{"error":"word_break_unavailable"}', "unknown_error": '{"error":"D:/private/trace"}'}[outcome]
        return subprocess.CompletedProcess([], 0, output, "")
    monkeypatch.setattr(display_name, "_run_worker", run)
    value = display_name.validate_report_display_name("环境降级测试壳体")
    assert value["preflight"]["reasons"] == [reason]
    assert value["preflight"]["budget_ms"] == 8000
    assert "private" not in str(value)
    display_name.validate_frozen_display_name(value)


def test_new_preflight_extensions_are_preserved_without_remeasurement(monkeypatch):
    display_name._measure.cache_clear()
    monkeypatch.setattr(display_name, "_run_worker", lambda *a, **kw: subprocess.CompletedProcess([], 1, "", ""))
    value = display_name.validate_report_display_name("兼容壳体")
    value["preflight"]["future"] = {"nested": [1, {"unknown": "retained"}]}
    value["preflight"]["font_fallback"]["future"] = {"nested": ["retained"]}
    original = deepcopy(value)
    monkeypatch.setattr(display_name, "_run_worker", lambda *a, **kw: pytest.fail("Must not remeasure frozen metadata"))
    display_name.validate_frozen_display_name(value)
    assert value == original


def test_temporary_fallback_does_not_poison_future_independent_analyses(monkeypatch):
    display_name._measure.cache_clear()
    calls = []
    def failed(*args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess([], 1, "", "")
    monkeypatch.setattr(display_name, "_run_worker", failed)
    first = display_name.validate_report_display_name("独立分析重试")
    second = display_name.validate_report_display_name("独立分析重试")
    assert len(calls) == 2
    assert first["text"] == second["text"]


def test_new_frozen_conservative_metadata_cannot_claim_real_measurement(monkeypatch):
    display_name._measure.cache_clear()
    monkeypatch.setattr(display_name, "_run_worker", lambda *a, **kw: subprocess.CompletedProcess([], 1, "", ""))
    value = display_name.validate_report_display_name("元数据真实性")
    value["preflight"]["estimated"] = False
    with pytest.raises(DFMError):
        display_name.validate_frozen_display_name(value)


def test_font_integrity_failure_is_not_disguised_as_browser_fallback(monkeypatch, tmp_path):
    display_name._measure.cache_clear()
    display_name._font_manifest.cache_clear()
    monkeypatch.setattr(display_name, "ASSET_DIR", tmp_path)
    monkeypatch.setattr(display_name, "_run_worker", lambda *a, **kw: pytest.fail("Corrupt resources must not launch browser"))
    try:
        with pytest.raises(DFMError) as error:
            display_name.validate_report_display_name("资源损坏")
        assert error.value.code == "report_display_name_unavailable"
    finally:
        display_name._font_manifest.cache_clear()


@pytest.mark.parametrize("name", ["前壳 A 款", "新的名称"])
def test_warm_cache_cannot_hide_missing_or_changed_controlled_font(real_layout, monkeypatch, tmp_path, name):
    first = display_name.validate_report_display_name("前壳 A 款")
    assert first["preflight"]["method"] == "chromium"
    monkeypatch.setattr(display_name, "ASSET_DIR", tmp_path)
    with pytest.raises(DFMError) as error:
        display_name.validate_report_display_name(name)
    assert error.value.code == "report_display_name_unavailable"
    display_name._font_manifest.cache_clear()


def test_missing_browser_is_real_nonblocking_fallback(real_layout, monkeypatch, tmp_path):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "no-browser-cache"))
    value = display_name.validate_report_display_name("无浏览器仍可分析")
    assert value["preflight"]["method"] == "conservative"
    assert value["preflight"]["reasons"] == ["chromium_missing"]


def test_unavailable_rare_glyph_is_measured_with_honest_coverage_limit(real_layout):
    value = display_name.validate_report_display_name("未知罕字\U000323af壳体")
    assert value["preflight"]["method"] == "chromium"
    assert "\U000323af" in value["preflight"]["font_fallback"]["possible_missing_characters"]
    assert "unverified" in value["preflight"]["font_fallback"]["coverage_status"]


@pytest.mark.parametrize("failure,expected", [
    ("missing", "chromium_missing"), ("launch", "chromium_launch_failed"), ("timeout", "chromium_timeout"),
])
def test_worker_classifies_browser_startup_failures_without_paths(real_layout, monkeypatch, failure, expected):
    from playwright import sync_api
    from tools.dfm.reporting import display_name_layout
    def launch(**kwargs):
        assert kwargs["timeout"] == 2500
        if failure == "timeout":
            raise sync_api.TimeoutError("private timeout")
        raise RuntimeError("Executable doesn't exist at D:/private" if failure == "missing" else "D:/private launch failure")
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: nullcontext(SimpleNamespace(chromium=SimpleNamespace(launch=launch))))
    result = display_name_layout.measure({"text":"启动故障", "cover_fields":display_name._fields(None)})
    assert result == {"error":expected}


def test_timeout_terminates_only_owned_python_node_and_chromium_tree(real_layout, tmp_path):
    import psutil
    probe = tmp_path / "owned_browser_probe.py"
    evidence = tmp_path / "owned_processes.json"
    probe.write_text('''import json,sys,time,subprocess
from pathlib import Path
import psutil
from playwright.sync_api import sync_playwright
sys.stdin.read()
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True,timeout=2500)
    spare=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])
    parent=psutil.Process()
    processes=[parent,*parent.children(recursive=True)]
    Path(sys.argv[1]).write_text(json.dumps([{'pid':x.pid,'created':x.create_time(),'name':x.name()} for x in processes]))
    time.sleep(30)
''', encoding="utf-8")
    started = time.perf_counter()
    try:
        with pytest.raises(subprocess.TimeoutExpired) as error:
            display_name._run_worker([sys.executable,str(probe),str(evidence)], input="", timeout=4,
                                     capture_output=True, text=True, encoding="utf-8", env=dict(os.environ),
                                     creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        assert time.perf_counter() - started < 8
        assert error.value.cleanup["tree_termination_requested"] is True
        assert error.value.cleanup["worker_exited"] is True
        if sys.platform == "win32":
            assert error.value.cleanup["remaining_owned_processes"] == 0
        assert evidence.exists(), "Probe must really start Chromium before exercising timeout"
        recorded = json.loads(evidence.read_text())
        assert any("node" in process["name"].lower() for process in recorded)
        assert any("chrome" in process["name"].lower() or "chromium" in process["name"].lower() for process in recorded)
        for entry in recorded:
            try:
                process = psutil.Process(entry["pid"])
                if process.create_time() == entry["created"]:
                    # Windows may briefly retain an exited PID object while
                    # kernel handles close; waiting on it proves termination.
                    process.wait(timeout=1)
            except psutil.NoSuchProcess:
                pass
    finally:
        # An assertion failure must not leave a deliberately stalled test tree.
        # PID plus creation time confines cleanup to this probe's own processes.
        if evidence.exists():
            for entry in json.loads(evidence.read_text()):
                try:
                    process = psutil.Process(entry["pid"])
                    if process.create_time() == entry["created"]:
                        process.kill()
                except psutil.NoSuchProcess:
                    pass


def test_early_parent_exit_does_not_leave_inherited_pipe_child_alive(tmp_path):
    import psutil
    from tools.dfm.reporting.bounded_process import run_bounded
    probe = tmp_path / "early_exit.py"
    evidence = tmp_path / "child.json"
    probe.write_text('''import json,sys,subprocess
from pathlib import Path
import psutil
sys.stdin.read()
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])
p=psutil.Process(child.pid)
Path(sys.argv[1]).write_text(json.dumps({'pid':p.pid,'created':p.create_time()}))
''',encoding="utf-8")
    try:
        with pytest.raises(subprocess.TimeoutExpired) as error:
            run_bounded([sys.executable,str(probe),str(evidence)], timeout=2)
        assert error.value.cleanup["tree_termination_requested"] is True
        entry=json.loads(evidence.read_text())
        try:
            process=psutil.Process(entry["pid"])
            if process.create_time()==entry["created"]:
                process.wait(timeout=1)
        except psutil.NoSuchProcess:
            pass
    finally:
        if evidence.exists():
            entry=json.loads(evidence.read_text())
            try:
                process=psutil.Process(entry["pid"])
                if process.create_time()==entry["created"]:
                    process.kill()
            except psutil.NoSuchProcess:
                pass


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job startup contract")
def test_windows_redirector_cannot_spawn_before_job_assignment(tmp_path, monkeypatch):
    import psutil
    from tools.dfm.reporting import bounded_process
    marker = tmp_path / "started.json"
    probe = tmp_path / "no_stdin_handshake.py"
    probe.write_text('''import json,sys,subprocess
from pathlib import Path
import psutil
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])
p=psutil.Process(child.pid)
Path(sys.argv[1]).write_text(json.dumps({'pid':p.pid,'created':p.create_time()}))
''', encoding="utf-8")
    assign = bounded_process._WindowsJob.assign
    checked = []
    def delayed_assign(job, process):
        # Widen the former Popen-to-Job race. Even the venv redirector must
        # remain suspended; waiting for stdin inside Python cannot ensure this.
        time.sleep(0.3)
        checked.append(process.pid)
        assert process.poll() is None
        assert not marker.exists()
        assert psutil.Process(process.pid).children() == []
        assign(job, process)
    monkeypatch.setattr(bounded_process._WindowsJob, "assign", delayed_assign)
    unrelated = subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        with pytest.raises(subprocess.TimeoutExpired) as error:
            bounded_process.run_bounded([sys.executable, str(probe), str(marker)], timeout=2)
        assert checked
        assert error.value.cleanup["remaining_owned_processes"] == 0
        assert error.value.cleanup["worker_exited"] is True
        assert unrelated.poll() is None
        entry = json.loads(marker.read_text(encoding="utf-8"))
        try:
            child = psutil.Process(entry["pid"])
            if child.create_time() == entry["created"]:
                child.wait(timeout=1)
        except psutil.NoSuchProcess:
            pass
    finally:
        unrelated.kill()
        unrelated.wait(timeout=1)
        if marker.exists():
            entry = json.loads(marker.read_text(encoding="utf-8"))
            try:
                child = psutil.Process(entry["pid"])
                if child.create_time() == entry["created"]:
                    child.kill()
            except psutil.NoSuchProcess:
                pass


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job startup contract")
@pytest.mark.parametrize("failure", ["assign", "resume"])
def test_windows_job_startup_failure_terminates_unstarted_owned_process(tmp_path, monkeypatch, failure):
    from tools.dfm.reporting import bounded_process
    marker = tmp_path / "must_not_start.txt"
    owned = []
    def fail(job, process):
        owned.append(process)
        raise OSError("controlled startup failure")
    monkeypatch.setattr(bounded_process._WindowsJob, failure, fail)
    with pytest.raises(OSError, match="controlled startup failure") as error:
        bounded_process.run_bounded([sys.executable, "-c",
            "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('started')", str(marker)], timeout=2)
    assert len(owned) == 1
    assert owned[0].poll() is not None
    assert error.value.cleanup["worker_exited"] is True
    assert not marker.exists()


def test_bounded_reporting_process_cancellation_is_separate_from_timeout():
    from tools.dfm.reporting.bounded_process import run_bounded, BoundedProcessCancelled
    started=time.monotonic()
    with pytest.raises(BoundedProcessCancelled) as error:
        run_bounded([sys.executable,"-c","import time; time.sleep(30)"], timeout=8,
                    cancelled=lambda: time.monotonic()-started>0.25)
    assert time.monotonic()-started<3
    assert error.value.cleanup["worker_exited"] is True


def test_worker_escapes_name_as_text_node():
    from tools.dfm.reporting.display_name_layout import _escape
    assert _escape('</div><script>alert("x")</script> &') == '&lt;/div&gt;&lt;script&gt;alert("x")&lt;/script&gt; &amp;'

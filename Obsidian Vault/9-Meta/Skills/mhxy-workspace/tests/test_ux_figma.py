"""ux_figma：不启动浏览器，用假的取稿接口测。"""
import base64
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ux_figma as f


@pytest.fixture
def figma(tmp_path, monkeypatch):
    item, calls = f.Figma("KEY1", tmp_path), []
    loaded = []

    def post(path, body, timeout=0):
        calls.append((path, body))
        if body.get("node_id") == f.NOWHERE:
            loaded.append(True)
            raise f.FigmaError("HTTP 502 Node not found")
        if path == "/fills":
            have = {"a", "b"} if loaded else {"a"}
            return {"images": {r: base64.b64encode(r.encode()).decode() for r in body["image_refs"] if r in have}}
        if path == "/export":
            before = [(p, b.get("node_id") or b.get("image_refs")) for p, b in calls]
            assert ("/nodes", body["node_ids"][0]) in before and ("/fills", ["a", "b"]) in before  # 没先读就导，图会缺一块
            return {"images": {"1:1": base64.b64encode(b"png").decode()}}
        assert loaded  # 没加载的页读出来是空的
        return {"document": {"fills": [{"imageRef": "b"}], "children": [{"strokes": [{"imageRef": "a"}]}, {"fills": None}]}, "components": {"1": {}}, "component_sets": {"2": {}}, "file_name": "稿子", "node_digest": "d"}
    monkeypatch.setattr(item, "post", post)
    return item, calls


def test_fills_load_other_pages_then_retry(figma):
    item, calls = figma
    assert item.fills(["a"]) == {"a": b"a"} and len(calls) == 1
    assert item.fills(["a", "b", "gone"]) == {"a": b"a", "b": b"b"}
    assert calls[-1][1]["image_refs"] == ["b", "gone"]


def test_document_has_official_shape(figma):
    data = figma[0].document()
    assert data["componentSets"] == {"2": {}} and data["name"] == "稿子" and data["lastModified"].endswith("Z")


def test_missing_board_is_an_error(figma):
    assert list(figma[0].boards(["1:1"], 2)) == [("1:1", b"png")]
    with pytest.raises(f.FigmaError, match="1:2"):
        list(figma[0].boards(["1:2"], 2))


def test_missing_program_does_not_open_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(f.subprocess, "Popen", lambda *a, **k: pytest.fail("不该启动"))
    with pytest.raises(f.FigmaError, match="没有取稿程序"):
        f.Figma("KEY1", tmp_path).__enter__()


@pytest.mark.parametrize("working, said", [({"ok": True}, "另一个取稿"), (None, "没关掉")])
def test_busy_port_says_how_to_free_it(tmp_path, monkeypatch, working, said):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "figma-cdp-bridge.exe").write_bytes(b"")
    monkeypatch.setattr(f, "get", lambda url, timeout=3: working if f.BRIDGE in url else {"Browser": "Chrome"})
    monkeypatch.setattr(f, "owner", lambda port: "42")
    clock = iter(range(0, 10000, 5))
    monkeypatch.setattr(f.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(f.time, "sleep", lambda _: None)
    monkeypatch.setattr(f.subprocess, "Popen", lambda *a, **k: pytest.fail("不该启动"))
    with pytest.raises(f.FigmaError, match=f"{said}.*taskkill /PID 42"):
        f.Figma("KEY1", tmp_path).__enter__()


def test_not_signed_in_closes_what_it_started(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "figma-cdp-bridge.exe").write_bytes(b"")
    started, closed = [], []

    class Process:
        pid = 7

        def __init__(self, args, **_):
            started.append(args)

        def poll(self):
            return None

        def terminate(self):
            closed.append("bridge")

        def wait(self, _):
            closed.append("browser")
    monkeypatch.setattr(f.subprocess, "Popen", Process)
    monkeypatch.setattr(f.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(f, "browser_path", lambda: Path("chrome.exe"))
    monkeypatch.setattr(f, "get", lambda url, timeout=3: {"cookie_status": {"has_credentials": False}} if started else None)
    clock = iter(range(0, 10000, 5))
    monkeypatch.setattr(f.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(f.time, "sleep", lambda _: None)
    with pytest.raises(f.FigmaError, match="login"):
        f.Figma("KEY1", tmp_path).__enter__()
    assert closed == ["bridge", "browser"]
    assert not any("headless" in a or "user-agent" in a or "AutomationControlled" in a for args in started for a in args)

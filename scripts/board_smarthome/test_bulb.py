from unittest.mock import Mock
import pytest
import bulb_watch as w
import matter_driver as m

TEST_MAC = "02:00:00:00:00:01"

@pytest.fixture(autouse=True)
def target(monkeypatch):
    monkeypatch.setattr(w, "MAC", TEST_MAC)
    monkeypatch.setattr(w, "IPV4", "192.0.2.1")
    monkeypatch.setattr(w, "IPV6", "fe80::1")

STA = (0, TEST_MAC + "\nflags=[AUTH][ASSOC][AUTHORIZED]")

@pytest.mark.parametrize("responses,expected", [
    ([(None, "")], "unknown"), ([(0, "FAIL")], "offline"),
    ([(0, "garbage")], "unknown"), ([STA,(0,"")], "online"),
    ([STA,(1,""),(0,"")], "online"), ([STA,(1,""),(1,"")], "wifi_only"),
    ([STA,(1,""),(None,"")], "unknown")])
def test_probe(monkeypatch,responses,expected):
    monkeypatch.setattr(w,"run",Mock(side_effect=responses))
    assert w.probe()[0] == expected

def test_transitions():
    d = {"state":"online"}
    for i in range(13):
        d,warn = w.advance(d,"wifi_only",30*i)
        assert warn == (i == 10)
        assert d["state"] == ("wifi_only" if i else "online")
    for i,s in enumerate(["unknown","online","offline","online","online"]):
        d,_ = w.advance(d,s,390+i*30)
        assert d["state"] == ("online" if i == 4 else "wifi_only")

def test_gap():
    d,_ = w.advance({"state":"online"},"offline",0)
    d,_ = w.advance(d,"offline",180)
    assert d["state"] == "online"

@pytest.fixture
def driver(tmp_path,monkeypatch):
    monkeypatch.setattr(m,"KVS_DIR",str(tmp_path))
    monkeypatch.setattr(m,"CHIP_TOOL",__file__)
    d = m.MatterDriver(22,state_file=str(tmp_path/"state"))
    d._chip = Mock(return_value=(0,"OnOff: TRUE"))
    d._network_generation = Mock(return_value=1)
    return d

def test_read(driver):
    d = driver
    assert d.available()
    assert d.get_state()["power"] == "on" and d._chip.call_count == 1
    d._last_read_ts -= 500
    d._avail_cache = None
    assert d.get_state()["power"] == "on" and d._chip.call_count == 2
    d._chip.return_value = (1,"failed")
    assert d.get_state(force=True)["error"]
    assert d.get_state()["error"] and d._chip.call_count == 3
    d._network_generation.return_value = 2
    d._chip.return_value = (0,"OnOff: FALSE")
    assert d.get_state()["power"] == "off" and d._chip.call_count == 4
    assert "error" not in m.json.loads(w.Path(d.state_file).read_text())

def test_write(driver):
    driver.get_state()
    driver._chip.side_effect = [(0,""),(0,"OnOff: FALSE")]
    assert driver.set_power("off")["power"] == "off"
    assert driver._chip.call_count == 3

def test_low_memory(tmp_path,monkeypatch):
    for name in ("STATE","INFO","LOG"):
        monkeypatch.setattr(w,name,tmp_path/name)
    w.write(w.STATE,"offline")
    monkeypatch.setattr(w,"probe",lambda: ("online","ipv4"))
    monkeypatch.setattr(w,"autorun",Mock())
    read = w.read
    monkeypatch.setattr(w,"read",lambda p,*a: "MemAvailable: 50000 kB" if p.name=="meminfo" else read(p,*a))
    w.tick()
    w.tick()
    assert w.read(w.STATE)=="online"
    w.autorun.assert_not_called()

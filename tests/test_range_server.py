import http.client
import json
import threading

import pytest

from tenderlens import range_server as rs


def test_parse_range():
    assert rs.parse_range("bytes=0-3", 10) == (0, 3)
    assert rs.parse_range("bytes=4-", 10) == (4, 9)
    assert rs.parse_range("bytes=-3", 10) == (7, 9)
    assert rs.parse_range("bytes=5-99", 10) == (5, 9)
    for bad in ("", "bytes=10-", "bytes=5-2", "bytes=-", "bytes=0-1,3-4", "items=0-1", "bytes=-0"):
        assert rs.parse_range(bad, 10) is None, bad


@pytest.fixture
def server(tmp_path):
    (tmp_path / "f.bin").write_bytes(bytes(range(100)))
    srv = rs.make_server(str(tmp_path))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def get(port, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/f.bin", headers=headers or {})
    r = c.getresponse()
    return r, r.read()


def test_range_gives_206_with_exactly_the_bytes(server):
    r, body = get(server, {"Range": "bytes=10-19"})
    assert r.status == 206 and body == bytes(range(10, 20))
    assert r.getheader("Content-Range") == "bytes 10-19/100" and r.getheader("Content-Length") == "10"
    r, body = get(server, {"Range": "bytes=-5"})
    assert r.status == 206 and body == bytes(range(95, 100))


def test_no_range_is_a_normal_200_that_announces_ranges(server):
    r, body = get(server)
    assert r.status == 200 and len(body) == 100 and r.getheader("Accept-Ranges") == "bytes"


def test_unsatisfiable_range_is_416(server):
    r, _ = get(server, {"Range": "bytes=500-"})
    assert r.status == 416 and r.getheader("Content-Range") == "bytes */100"


def test_selftest_and_usage(tmp_path):
    (tmp_path / "bids.parquet").write_bytes(b"PAR1" + b"x" * 50)
    assert rs.main(["--selftest", str(tmp_path)]) == 0
    assert rs.main(["--selftest", str(tmp_path / "none")]) == 1
    assert rs.main([]) == 2 and rs.main([str(tmp_path / "missing")]) == 2 and rs.main([str(tmp_path), "x"]) == 2


def test_requests_are_counted_per_page_load_and_the_budget_table_flags_a_page(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "t.parquet").write_bytes(b"PAR1" + b"x" * 20)
    (tmp_path / "explore.html").write_text("<html></html>")
    rs.STATS.pages.clear()
    srv = rs.make_server(str(tmp_path))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        for method, path, hdr in [("GET", "/explore.html?tid=900001", {}), ("HEAD", "/data/t.parquet", {}), ("GET", "/data/t.parquet", {"Range": "bytes=0-3"}),
                                  ("GET", "/favicon.ico", {}), ("GET", "/explore.html?org=a", {}), ("HEAD", "/data/t.parquet", {})]:
            c.request(method, path, headers=hdr)
            c.getresponse().read()
        c.request("GET", "/__stats")
        stats = json.loads(c.getresponse().read())
    finally:
        srv.shutdown()
    assert [p["page"] for p in stats] == ["/explore.html?tid=900001", "/explore.html?org=a"]
    assert (stats[0]["parquet"], stats[0]["head"], stats[0]["ranges"]) == (2, 1, 1) and stats[1]["parquet"] == 1
    text, ok = rs.budget_table(stats, 1)
    assert not ok and "FAIL" in text and "t.parquet x2" in text
    assert rs.budget_table(stats, 2)[1] is True

from wpi.evidence.models import EvidenceItem
from wpi.evidence.suspects import exact_pattern, file_pattern, suspect_groups
from wpi.evidence.trace_tasks import lcp_time

PAGE = "https://shop.example/"
SCRIPTS = EvidenceItem(id="trace.scripts", source="trace", kind="script", data={
    "page": PAGE,
    "scripts_ms": {"no script": 300, PAGE: 80, "https://cdn.ads.test/a.js": 200,
                   "https://px.ads.test/b.js": 50, "https://shop.example/app.js": 120},
    "before_lcp_ms": {"https://shop.example/app.js": 120},
})
BLOCKING = EvidenceItem(id="psi.lab.render-blocking", source="psi", kind="resources", data={
    "files": [{"url": "https://shop.example/main.css", "totalBytes": 9000}]})
ITEMS = [SCRIPTS, BLOCKING]


def ids(groups):
    return [g.id for g in groups]


def test_main_thread_groups_by_domain_with_one_pattern_per_host():
    groups = suspect_groups(ITEMS, {"tbt"}, PAGE)
    assert ids(groups) == ["suspect.ads.test", "suspect.shop.example"]
    ads = groups[0].data
    assert ads["trace_ms"] == 250
    assert ads["patterns"] == ["*://cdn.ads.test:*/*", "*://px.ads.test:*/*"]


def test_the_page_host_is_blocked_file_by_file_never_whole():
    groups = suspect_groups(ITEMS, {"tbt", "lcp"}, "https://example.shop/")
    shop = next(g for g in groups if g.id == "suspect.shop.example").data
    # the trace saw the page on shop.example, so that host can't be blocked whole
    assert shop["patterns"] == ["https://shop.example/app.js", "https://shop.example/main.css"]


def test_file_pattern_drops_the_query_and_stars_pattern_syntax():
    assert file_pattern("https://h.test:8080/a/(b)+c.js?v=2#x") == "https://h.test:8080/a/*b**c.js"


def test_page_and_unattributed_time_are_not_suspects():
    groups = suspect_groups(ITEMS, {"tbt"}, PAGE)
    urls = {f["url"] for g in groups for f in g.data["files"]}
    assert PAGE not in urls and "no script" not in urls


def test_lcp_only_run_keeps_lcp_files_and_drops_tbt_only_scripts():
    groups = suspect_groups(ITEMS, {"lcp"}, PAGE)
    assert ids(groups) == ["suspect.shop.example"]
    files = {f["url"]: f["roles"] for f in groups[0].data["files"]}
    assert files == {"https://shop.example/main.css": ["render_blocking"],
                     "https://shop.example/app.js": ["script"]}


SHIFTS = [
    EvidenceItem(id="shift.1", source="shift", kind="shift", data={"ran_before": {
        "scripts_ms": {"https://cdn.widgets.test/w.js": 36, "no script": 8},
        "finished": ["https://shop.example/font.woff2"]}}),
    EvidenceItem(id="shift.2", source="shift", kind="shift", data={"ran_before": {
        "scripts_ms": {"https://cdn.widgets.test/w.js": 20}, "finished": []}}),
]


def click(n, inp_ms, scripts_ms):
    return EvidenceItem(id=f"inp.lab.{n}", source="interaction", kind="interaction", data={
        "role": "button", "name": f"Menu {n}", "why": "x", "inp_ms": inp_ms,
        "scripts_ms": scripts_ms})


def test_inp_suspects_lead_with_the_scripts_in_the_slowest_click():
    fast = click(1, 40, {"https://px.ads.test/b.js": 30})
    slow = click(2, 804, {"https://kbb.test/banner.js": 57, PAGE: 470, "no script": 107})
    groups = suspect_groups([*ITEMS, fast, slow], {"inp"}, PAGE)
    assert ids(groups) == ["suspect.kbb.test", "suspect.ads.test", "suspect.shop.example"]
    kbb, ads, _ = (g.data for g in groups)
    assert (kbb["click_ms"], kbb["files"][0]["roles"]) == (57, ["script_in_click"])
    # the load's scripts follow; a fast click adds nothing
    assert ads["click_ms"] == 0 and all(f["roles"] == ["script"] for f in ads["files"])


def test_cls_suspects_are_what_ran_just_before_a_shift():
    groups = suspect_groups([*ITEMS, *SHIFTS], {"cls"}, PAGE)
    assert ids(groups) == ["suspect.widgets.test", "suspect.shop.example"]
    widgets, shop = (g.data for g in groups)
    # the largest time before one shift, not a sum: two shifts can share the tasks before them
    assert (widgets["ms_before_shift"], widgets["evidence_ids"]) == (36, ["shift.1", "shift.2"])
    assert widgets["files"][0]["roles"] == ["script_before_shift"]
    assert shop["files"][0]["roles"] == ["finished_before_shift"]


CHECK = EvidenceItem(id="psi.lab.unused-css-rules", source="psi", kind="check", data={
    "title": "Reduce unused CSS", "savings": {"LCP": 300, "FCP": 450}, "failed": [],
    "elements": [], "files": [{"url": "https://cdn.styles.test/site.css"}]})


def test_files_a_failed_psi_check_names_are_suspects_for_the_failing_metrics_it_tags():
    groups = suspect_groups([*ITEMS, CHECK], {"lcp"}, PAGE)
    styles = next(g for g in groups if g.id == "suspect.styles.test").data
    assert styles["files"][0]["roles"] == ["psi_check"]
    assert (styles["metrics"], styles["evidence_ids"]) == (["lcp"], ["psi.lab.unused-css-rules"])
    # FCP is never tested, and the check has no TBT tag
    assert "suspect.styles.test" not in ids(suspect_groups([*ITEMS, CHECK], {"tbt"}, PAGE))


def lcp_event(name, ts_ms, size=100):
    return {"name": name, "ts": ts_ms * 1000, "args": {"frame": "F", "data": {"size": size}}}


def test_lcp_time_takes_the_last_event_and_an_invalidate_cancels_it():
    candidate = "largestContentfulPaint::Candidate"
    invalidate = "largestContentfulPaint::Invalidate"
    events = {candidate: [lcp_event(candidate, 500), lcp_event(candidate, 900)], invalidate: []}
    assert lcp_time(events, "F", 0) == 900_000
    events[invalidate] = [lcp_event(invalidate, 1000)]
    assert lcp_time(events, "F", 0) is None


def test_exact_pattern_keeps_the_query_and_escapes_syntax():
    assert exact_pattern("https://h.test:8080/a/(b).js?id=a+b#x") == (
        "https://h.test:8080/a/\\(b\\).js?id=a\\+b")
    assert exact_pattern("https://h.test/app.js") == "https://h.test/app.js?"

from collections import defaultdict
from urllib.parse import urlsplit

from wpi.evidence.loads import slowest_click
from wpi.evidence.models import EvidenceItem
from wpi.evidence.trace_extract import site

URLPATTERN_SYNTAX = set(":*?+(){}\\")


def add(files: dict, url: str, role: str, metric: str, item: EvidenceItem, **facts) -> None:
    # one row per file: the same script can be behind LCP and TBT
    row = files.setdefault(
        url, {"url": url, "roles": [], "metrics": [], "evidence_ids": []})
    for key, value in (("roles", role), ("metrics", metric), ("evidence_ids", item.id)):
        if value not in row[key]:
            row[key].append(value)
    row.update(facts)


def suspect_files(by_id: dict[str, EvidenceItem], metrics: set[str]) -> dict[str, dict]:
    files = {}
    scripts = by_id.get("trace.scripts")
    if "lcp" in metrics:
        lcp = by_id.get("trace.insight.lcp_breakdown")
        if lcp and lcp.data.get("url"):
            # the LCP resource is the symptom: the work that delays it is the suspect
            add(files, lcp.data["url"], "lcp_resource", "lcp", lcp)
        blocking = by_id.get("psi.lab.render-blocking")
        for f in blocking.data["files"] if blocking else []:
            add(files, f["url"], "render_blocking", "lcp", blocking,
                psi_bytes=f.get("totalBytes"))
        for url, ms in scripts.data["before_lcp_ms"].items() if scripts else []:
            add(files, url, "script", "lcp", scripts, trace_ms_before_lcp=ms)
    if "tbt" in metrics and scripts:
        for url, ms in scripts.data["scripts_ms"].items():
            add(files, url, "script", "tbt", scripts, trace_ms=ms)
    if "cls" in metrics:
        # the element that moved is the symptom: what ran just before the shift is the suspect
        for shift in (i for i in by_id.values() if i.source == "shift"):
            ran = shift.data.get("ran_before") or {}
            for url, ms in ran.get("scripts_ms", {}).items():
                add(files, url, "script_before_shift", "cls", shift)
                # not a sum: two shifts can share a before frame, and so the same tasks
                files[url]["ms_before_shift"] = max(files[url].get("ms_before_shift", 0), ms)
            for url in ran.get("finished", []):
                add(files, url, "finished_before_shift", "cls", shift)
    if "inp" in metrics:
        # what ran during the slowest lab click first; any script the page loaded can add a
        # handler to it, so the load's scripts follow
        click = slowest_click(list(by_id.values()))
        for url, ms in click.data["scripts_ms"].items() if click else []:
            add(files, url, "script_in_click", "inp", click, click_ms=ms)
        for url, ms in scripts.data["scripts_ms"].items() if scripts else []:
            add(files, url, "script", "inp", scripts, trace_ms=ms)
    # a failed PageSpeed check counts against each failing metric it is tagged with
    for check in (i for i in by_id.values() if i.kind == "check"):
        tags = {tag.lower() for tag in check.data.get("savings") or {}}
        for metric in sorted(tags & metrics):
            for f in check.data["files"]:
                add(files, f["url"], "psi_check", metric, check)
    return files


def file_pattern(url: str) -> str:
    parts = urlsplit(url)
    # without the query the pattern matches the file with any query; a character that
    # URLPattern reads as syntax becomes *, which still matches that character
    path = "".join("*" if c in URLPATTERN_SYNTAX else c for c in parts.path)
    return f"{parts.scheme}://{parts.netloc}{path}"


# Escape URLPattern syntax characters in a string so they are treated literally.
def escape(text: str) -> str:
    return "".join("\\" + c if c in URLPATTERN_SYNTAX else c for c in text)


# Return a URL pattern that matches the URL exactly, with escaped syntax characters.
def exact_pattern(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"not an http(s) URL: {url}")
    # the query is kept, so files that share a path (load.php?modules=a, =b) stay apart;
    # a bare ? matches only no query; escaped syntax characters match literally
    return f"{parts.scheme}://{parts.netloc}{escape(parts.path)}?{escape(parts.query)}"


def block_patterns(files: list[dict], page_hosts: set[str]) -> list[str]:
    patterns = []
    for host in sorted({urlsplit(f["url"]).hostname for f in files}):
        if host in page_hosts:
            # blocking the whole host would block the page itself: block its files one by one
            patterns += sorted({file_pattern(f["url"]) for f in files
                                if urlsplit(f["url"]).hostname == host})
        else:
            # mock_network matches one URL pattern per mock: a group needs one per host
            patterns.append(f"*://{host}:*/*")
    return patterns


def group_item(domain: str, files: list[dict], page_site: str,
               page_hosts: set[str]) -> EvidenceItem:
    data = {
        "domain": domain,
        "party": "first" if domain == page_site else "third",
        "metrics": sorted({m for f in files for m in f["metrics"]}),
        "patterns": block_patterns(files, page_hosts),
        "trace_ms": sum(f.get("trace_ms", 0) for f in files),
        "trace_ms_before_lcp": sum(f.get("trace_ms_before_lcp", 0) for f in files),
        "ms_before_shift": sum(f.get("ms_before_shift", 0) for f in files),
        "click_ms": sum(f.get("click_ms", 0) for f in files),
        "files": files,
        "evidence_ids": sorted({i for f in files for i in f["evidence_ids"]}),
    }
    return EvidenceItem(id=f"suspect.{domain}", source="suspects", kind="suspect", data=data)


def suspect_groups(items: list[EvidenceItem], metrics: set[str], url: str) -> list[EvidenceItem]:
    by_id = {item.id: item for item in items}
    scripts = by_id.get("trace.scripts")
    # the page after redirects, as the trace saw it
    page_url = scripts.data["page"] if scripts else url
    groups = defaultdict(list)
    for f in suspect_files(by_id, metrics).values():
        # only http(s) files other than the page can be blocked in a test
        if f["url"].startswith("http") and f["url"] != page_url:
            groups[site(f["url"])].append(f)
    # the asked URL may redirect to another host: neither host can be blocked whole
    page_hosts = {urlsplit(url).hostname, urlsplit(page_url).hostname}
    suspects = [group_item(domain, files, site(page_url), page_hosts)
                for domain, files in groups.items()]
    # click_ms is 0 outside INP runs, so the order there is unchanged
    suspects.sort(key=lambda s: (s.data["click_ms"], s.data["trace_ms"],
                                 s.data["trace_ms_before_lcp"], s.data["ms_before_shift"]),
                  reverse=True)
    return suspects

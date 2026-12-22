"""Which pages leave the index after a crawl (Q12; Design Brief, "Page selection").

Whatever the crawl, a page it fetched and found gone leaves at once:

- it answered 404 or 410;
- it redirected: the new address is indexed and the old one removed;
- it is now too short to index.

A weekly crawl that ran to its own end over the whole site also counts the
pages it missed. A page no link reaches any more, or one that fails with
another error (a timeout, a server error), is counted once per weekly crawl,
and leaves when the count reaches the configured number, two by default. A
crawl that reaches the page again sets its count back to zero.

A page is never counted on a guess. A crawl that was cut short, hit the page
cap, covered one scope prefix, or gave up on the page's domain says nothing
about the pages it did not fetch.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlparse

from owe_index import PageState
from owe_index_builder.integrate.sources import LoadedPages

GONE_STATUS = (404, 410)


@dataclass
class RemovalPlan:
    remove: dict[str, str] = field(default_factory=dict)  # url -> why it leaves
    missed: dict[str, int] = field(default_factory=dict)  # url -> its new count


def plan_removals(
    states: Mapping[str, PageState],
    loaded: LoadedPages,
    *,
    sweep: bool,
    crawls_before_removal: int,
    blocked_domains: Iterable[str] = (),
) -> RemovalPlan:
    """Decide what leaves. ``sweep`` is true only for a complete weekly crawl of the whole site."""
    plan = RemovalPlan()
    blocked = set(blocked_domains)
    for url, state in states.items():
        failure = loaded.crawl_failures.get(url)
        if url in loaded.redirects:
            target = loaded.redirects[url]
            plan.remove[url] = f"redirects to {target}" if target else "redirects off the site"
        elif url in loaded.thin_urls:
            plan.remove[url] = "now too short to index"
        elif failure is not None and failure.get("status_code") in GONE_STATUS:
            plan.remove[url] = f"HTTP {failure['status_code']}"
        elif url in loaded.reached:
            if state.missed_sweeps:
                plan.missed[url] = 0
        elif sweep and (urlparse(url).hostname or "") not in blocked:
            count = state.missed_sweeps + 1
            why = (
                f"could not be fetched ({failure.get('error') or 'error'})"
                if failure is not None
                else "no link reaches it"
            )
            if count >= crawls_before_removal:
                plan.remove[url] = f"{why}, {count} weekly crawl(s) in a row"
            else:
                plan.missed[url] = count
    return plan

"""The ceiling that stops one bad pass emptying an index (FR-25).

The ClickUp and Notion cleanup sweeps both ask the same question at the same
point: this pass has confirmed N documents gone out of M it knows about, may
it remove them? The answer must be no when N is a large share of M, because a
source that 404s for everything after a bad deploy, or a credential that lost
its workspace, looks exactly like a workspace somebody emptied on purpose.

It lives here rather than once per connector because the two copies had
already drifted. ClickUp allowed one removal whatever the arithmetic said;
Notion compared a bare ratio, so with a 5% ceiling and fewer than twenty known
pages, one page out was 5.3% and was refused. A small Notion index could never
remove anything at all, and the sweep said so in the log every weekend.

One removal is always allowed. The ceiling exists to stop a wholesale
deletion, not to make deletion impossible.
"""

from __future__ import annotations


def refusal(
    *, ready: int, known: int, ceiling: float, noun: str, setting: str
) -> str | None:
    """Why this pass must not remove anything, or None to go ahead.

    `ceiling` is a fraction of `known`, and 0 disables the check. The returned
    string is the operator-facing message: the caller logs it at ERROR and
    puts it on the report, because a refusal here means either the source or
    the index is wrong and somebody has to look.
    """
    if not ceiling or ready <= max(1, int(known * ceiling)):
        return None
    return (
        f"refusing to remove {ready} of {known} {noun}(s): past the "
        f"{ceiling:.0%} ceiling ({setting}). Nothing was removed."
    )
